#include "ccx.h"

#include <string.h>

enum { C_TYPES = 512, C_RECORDS = 128, C_MEMBERS = 64, C_LOCALS = 512 };
typedef enum {
    C_INT, C_LONG, C_VOID, C_POINTER, C_RECORD, C_FUNCTION, C_UINT, C_ULONG,
    C_CHAR, C_SCHAR, C_UCHAR, C_ARRAY, C_ENUM, C_BOOL, C_SHORT, C_USHORT, C_LLONG, C_ULLONG
} CKind;
typedef unsigned CType;
enum { QUAL_CONST = 1, QUAL_VOLATILE = 2 };

typedef struct {
    CKind kind;
    unsigned ref, extent;
    int qualified;
} CTypeInfo;

typedef struct {
    char name[NAME_SIZE];
    CType type;
    unsigned offset;
    int method;
} Member;

typedef struct {
    char name[NAME_SIZE];
    unsigned count, size, alignment;
    int complete, is_union, exported, public_layout;
    const SourceModule *owner;
    Member members[C_MEMBERS];
} Record;

typedef struct {
    CType result;
    unsigned argc;
    CType args[MAX_ARGS];
} Prototype;

typedef struct {
    char name[NAME_SIZE];
    CType type;
} Parameter;

typedef struct {
    Prototype type;
    Parameter params[MAX_ARGS];
} Declarator;

typedef struct {
    CType type;
    Value value;
    int lvalue;
} Expr;

enum { LVALUE = 1, AGGREGATE_TEMPORARY = 2 };

typedef struct {
    char name[NAME_SIZE];
    Expr object;
    int alias, global_index;
} Local;

typedef struct {
    const SourceModule *module;
    Local name;
} ExportedName;

typedef struct {
    const SourceModule *module;
    char name[NAME_SIZE];
    int exported;
} ForeignName;

typedef struct {
    unsigned repeat;
    int done;
} Loop;

typedef struct {
    int64_t value;
    unsigned block;
} Case;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    unsigned block;
    int defined;
} Label;

typedef struct {
    Case labels[MAX_BLOCKS];
    unsigned count;
    CType type;
    int fallback;
} Switch;

typedef struct {
    Parser *p;
    Module *module;
    const Target *target;
    SourceModule *unit;
    const SourceModule *entry;
    int exporting;
    unsigned char function_exports[MAX_FUNCS], global_exports[MAX_GLOBALS], enum_exports[C_RECORDS];
    ExportedName *exports;
    ForeignName *foreign;
    unsigned export_count, foreign_count;
    CTypeInfo types[C_TYPES];
    unsigned type_count, record_count;
    Record records[C_RECORDS];
    char enums[C_RECORDS][NAME_SIZE];
    unsigned enum_count, constant_depth;
    Prototype prototypes[MAX_FUNCS];
    Prototype function_types[C_TYPES];
    unsigned function_type_count;
    CType global_types[MAX_GLOBALS];
    Local locals[C_LOCALS];
    unsigned local_count;
    Label labels[MAX_BLOCKS];
    unsigned label_count;
    Function *fn;
    Prototype *proto;
    Loop *loop;
    Switch *selection;
    int *break_target;
    int block;
} Frontend;

static int is(Frontend *c, const char *token)
{
    return !strcmp(c->p->text, token);
}

static const Local *ordinary(Frontend *c, const char *id)
{
    unsigned i = c->local_count;
    while (i--)
        if (!strcmp(c->locals[i].name, id))
            return &c->locals[i];
    return NULL;
}

static const SourceModule *read_name(Frontend *c, Parser *p, char id[NAME_SIZE])
{
    unsigned i;
    Location loc = p->loc;
    name(p, id);
    if (!c->unit || !take(p, "::"))
        return NULL;
    for (i = 0; i < c->unit->import_count; ++i) {
        const SourceImport *import = &c->unit->imports[i];
        if (!strcmp(id, import->alias)) {
            name(p, id);
            return import->module;
        }
    }
    fail(loc, "unknown module import alias", id);
}

static void scoped_symbol(char out[NAME_SIZE], const SourceModule *unit, const char *id, Location loc)
{
    if (!unit) {
        strcpy(out, id);
        return;
    }
    if (sizeof "ccx.module." + strlen(unit->name) + 1 + strlen(id) > NAME_SIZE)
        fail(loc, "qualified module symbol exceeds length limit", id);
    strcpy(out, "ccx.module.");
    strcat(out, unit->name);
    strcat(out, ".");
    strcat(out, id);
}

static ForeignName *foreign_name(Frontend *c, const SourceModule *unit, const char *id)
{
    unsigned i;
    for (i = 0; i < c->foreign_count; ++i)
        if (c->foreign[i].module == unit && !strcmp(c->foreign[i].name, id))
            return &c->foreign[i];
    return NULL;
}

static int accessible_symbol(Frontend *c, const SourceModule *imported, const char *id, int exported)
{
    const ForeignName *binding;
    if (!imported)
        return 1;
    binding = foreign_name(c, imported, id);
    return binding ? binding->exported : exported;
}

static void add_foreign_name(Frontend *c, const char *id, Location loc)
{
    char scoped[NAME_SIZE];
    ForeignName *binding = foreign_name(c, c->unit, id);
    if (binding) {
        binding->exported |= c->exporting;
        return;
    }
    scoped_symbol(scoped, c->unit, id, loc);
    if (ir_function(c->module, scoped) >= 0 || ir_global(c->module, scoped) >= 0)
        fail(loc, "conflicting C ABI binding and module declaration", id);
    c->foreign = host_resize(c->foreign, (c->foreign_count + 1) * sizeof *c->foreign);
    binding = &c->foreign[c->foreign_count++];
    binding->module = c->unit;
    binding->exported = c->exporting;
    strcpy(binding->name, id);
}

static void object_symbol(Frontend *c, char out[NAME_SIZE], const SourceModule *unit,
                          const char *id, Location loc)
{
    scoped_symbol(out, foreign_name(c, unit, id) ? NULL : unit, id, loc);
}

static void function_symbol(Frontend *c, char out[NAME_SIZE], const SourceModule *unit,
                            const char *id, Location loc)
{
    if (unit && unit == c->entry && !strcmp(id, "main"))
        strcpy(out, "main");
    else
        object_symbol(c, out, unit, id, loc);
}

static const Local *file_name(Frontend *c, const SourceModule *unit, const char *id)
{
    unsigned i;
    if (!unit)
        return ordinary(c, id);
    for (i = 0; i < c->export_count; ++i)
        if (c->exports[i].module == unit && !strcmp(c->exports[i].name.name, id))
            return &c->exports[i].name;
    return NULL;
}

static void export_name(Frontend *c, const Local *local)
{
    if (c->unit && c->exporting && !file_name(c, c->unit, local->name)) {
        c->exports = host_resize(c->exports, (c->export_count + 1) * sizeof *c->exports);
        c->exports[c->export_count++] = (ExportedName){c->unit, *local};
    }
}

static int integer_specifier(const char *token)
{
    return !strcmp(token, "int") || !strcmp(token, "short") || !strcmp(token, "long") ||
           !strcmp(token, "char") || !strcmp(token, "signed") || !strcmp(token, "unsigned");
}

static int qualifier(const char *token)
{
    if (!strcmp(token, "const"))
        return QUAL_CONST;
    if (!strcmp(token, "volatile"))
        return QUAL_VOLATILE;
    return 0;
}

static int take_qualifiers(Parser *p)
{
    int flags = 0, next_flag;
    while ((next_flag = qualifier(p->text)) != 0) {
        flags |= next_flag;
        next(p);
    }
    return flags;
}

static int identifier(const char *s);

static int type_token(Frontend *c, const Parser *p)
{
    const char *token = p->text;
    if (integer_specifier(token) || !strcmp(token, "_Bool") || !strcmp(token, "void") ||
        qualifier(token) || !strcmp(token, "struct") || !strcmp(token, "union") || !strcmp(token, "enum"))
        return 1;
    if (identifier(token)) {
        Parser look = *p;
        char id[NAME_SIZE];
        const SourceModule *module = read_name(c, &look, id);
        const Local *entry = file_name(c, module, id);
        return entry && entry->alias;
    }
    return 0;
}

static CType intern_extent(Frontend *c, CKind kind, unsigned ref, unsigned extent, int qualified)
{
    unsigned i;
    for (i = 0; i < c->type_count; ++i) {
        CTypeInfo t = c->types[i];
        if (t.kind == kind && t.ref == ref && t.extent == extent && t.qualified == qualified)
            return i;
    }
    if (i == C_TYPES)
        fail(c->p->loc, "too many C types", NULL);
    c->types[c->type_count++] = (CTypeInfo){kind, ref, extent, qualified};
    return i;
}

static CType intern(Frontend *c, CKind kind, unsigned ref, int qualified)
{
    return intern_extent(c, kind, ref, 0, qualified);
}

static CType scalar(Frontend *c, CKind kind)
{
    return intern(c, kind, 0, 0);
}

static CKind kind(Frontend *c, CType type)
{
    return c->types[type].kind;
}

static int character_type(Frontend *c, CType t)
{
    CKind k = kind(c, t);
    return k == C_CHAR || k == C_SCHAR || k == C_UCHAR;
}

static int character_signed(Frontend *c, CType t)
{
    CKind k = kind(c, t);
    return k == C_SCHAR || (k == C_CHAR && c->target->char_signed);
}

static CType qualification(Frontend *c, CType type, int qualified)
{
    CTypeInfo t = c->types[type];
    return intern_extent(c, t.kind, t.ref, t.extent, qualified);
}

static CType pointer(Frontend *c, CType type)
{
    return intern(c, C_POINTER, type, 0);
}

static CType pointed(Frontend *c, CType type, Location loc)
{
    if (kind(c, type) != C_POINTER)
        fail(loc, "expected pointer operand", NULL);
    return c->types[type].ref;
}

static CType array_element(Frontend *c, CType type)
{
    CTypeInfo t = c->types[type];
    return t.qualified ? qualification(c, t.ref, t.qualified | c->types[t.ref].qualified) : t.ref;
}

static Type lower_type(Frontend *c, CType type, Location loc)
{
    switch (kind(c, type)) {
    case C_INT: case C_UINT: case C_CHAR: case C_SCHAR: case C_UCHAR: case C_ENUM: case C_BOOL:
    case C_SHORT: case C_USHORT: return I32;
    case C_LONG: case C_ULONG: case C_LLONG: case C_ULLONG: return I64;
    case C_POINTER: case C_FUNCTION: return PTR;
    case C_VOID: return VOID;
    case C_RECORD: case C_ARRAY: fail(loc, "aggregate parameter or return is not supported", NULL);
    }
    fail(loc, "unrecognized C type", NULL);
}

static unsigned rounded(unsigned size, unsigned alignment)
{
    return (size + alignment - 1) & ~(alignment - 1);
}

static int complete_record(Frontend *c, const Record *record)
{
    return record->complete && (!record->owner || record->owner == c->unit || record->public_layout);
}

static unsigned layout(Frontend *c, CType type, unsigned *alignment, Location loc)
{
    const Target *target = c->target;
    Record *r;
    switch (kind(c, type)) {
    case C_CHAR: case C_SCHAR: case C_UCHAR: case C_BOOL: *alignment = 1; return 1;
    case C_SHORT: case C_USHORT: *alignment = 2; return 2;
    case C_INT: case C_UINT: case C_ENUM: *alignment = target->int_align; return 4;
    case C_LONG: case C_ULONG: case C_LLONG: case C_ULLONG: *alignment = target->long_align; return 8;
    case C_POINTER: *alignment = target->ptr_align; return 8;
    case C_ARRAY: {
        unsigned extent = c->types[type].extent;
        unsigned size = layout(c, array_element(c, type), alignment, loc);
        if (!extent || extent > MAX_GLOBAL_SIZE / size)
            fail(loc, "incomplete array or object size exceeds limit", NULL);
        return extent * size;
    }
    case C_RECORD:
        r = &c->records[c->types[type].ref];
        if (!complete_record(c, r))
            fail(loc, "incomplete structure type", r->name);
        *alignment = r->alignment;
        return r->size;
    case C_VOID: case C_FUNCTION:
        fail(loc, "type has no object layout", NULL);
    }
    fail(loc, "unrecognized object type", NULL);
}

static int tag_id(Frontend *c, const char *tag)
{
    unsigned i;
    for (i = 0; i < c->record_count; ++i)
        if (!strcmp(c->records[i].name, tag))
            return (int)i;
    return -1;
}

static Member *member(Record *r, const char *name)
{
    unsigned i;
    for (i = 0; i < r->count; ++i)
        if (!strcmp(r->members[i].name, name))
            return &r->members[i];
    return NULL;
}

static void decimal(char *out, unsigned value)
{
    char digits[16];
    unsigned n = 0;
    do {
        digits[n++] = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    while (n)
        *out++ = digits[--n];
    *out = 0;
}

static void numbered(char out[NAME_SIZE], char prefix, unsigned n)
{
    out[0] = prefix;
    decimal(out + 1, n);
}

static void method_name(char out[NAME_SIZE], const char *tag, const char *name, Location loc)
{
    char tag_size[16], name_size[16];
    decimal(tag_size, (unsigned)strlen(tag));
    decimal(name_size, (unsigned)strlen(name));
    if (sizeof "__ccx_m_" + 3 + strlen(tag_size) + strlen(tag) +
        strlen(name_size) + strlen(name) > NAME_SIZE)
        fail(loc, "method symbol is too long", name);
    strcpy(out, "__ccx_m_");
    strcat(out, tag_size);
    strcat(out, "_");
    strcat(out, tag);
    strcat(out, "_");
    strcat(out, name_size);
    strcat(out, "_");
    strcat(out, name);
}

static Type abi_type(Frontend *c, CType t, Byval *byval, Location loc)
{
    if (kind(c, t) == C_RECORD) {
        byval->size = layout(c, t, &byval->alignment, loc);
        if (!valid_byval(*byval))
            fail(loc, "aggregate exceeds the supported ABI size or alignment", NULL);
        return PTR;
    }
    return lower_type(c, t, loc);
}

static int add_function(Frontend *c, Location loc, const char *symbol, const Prototype *sig)
{
    Function *f;
    unsigned a;
    int id = ir_function(c->module, symbol);
    if (id >= 0) {
        Prototype *previous = &c->prototypes[id];
        if (previous->result != sig->result || previous->argc != sig->argc)
            fail(loc, "incompatible function declaration", symbol);
        for (a = 0; a < sig->argc; ++a)
            if (previous->args[a] != sig->args[a])
                fail(loc, "incompatible function parameter type", symbol);
        return id;
    }
    if (c->module->count == MAX_FUNCS)
        fail(loc, "too many functions", NULL);
    id = (int)c->module->count++;
    c->prototypes[id] = *sig;
    f = &c->module->functions[id];
    f->loc = loc;
    f->declared = 1;
    f->argc = sig->argc;
    f->result = abi_type(c, sig->result, &f->return_layout, loc);
    strcpy(f->name, symbol);
    for (a = 0; a < sig->argc; ++a) {
        char id_name[NAME_SIZE];
        unsigned index;
        Byval b = {0};
        Type t = abi_type(c, sig->args[a], &b, loc);
        numbered(id_name, 'a', a);
        index = ir_define(f, loc, id_name, t, -1, -1);
        f->def[index].byval = b;
    }
    return id;
}

static CType base_type(Frontend *c, int file_scope);
static Expr constant_expression(Frontend *c, int minimum);
static void static_assertion(Frontend *c);
static int unsigned_type(Frontend *c, CType t);
static CType promoted(Frontend *c, CType a, CType b);
static Expr rvalue(CType type, Value value);
static Value integer(Location loc, int64_t n);
static Local *local(Frontend *c, const char *name, Expr object, int alias, unsigned scope,
                    Location loc);

static CType declarator_type(Frontend *c, CType type)
{
    while (take(c->p, "*"))
        type = intern(c, C_POINTER, type, take_qualifiers(c->p));
    return type;
}

static int identifier(const char *s)
{
    char ch = *s;
    return ch == '_' || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z');
}

static CType declarator(Frontend *c, CType base, char id[NAME_SIZE], int required);

static void parameter_list(Frontend *c, Declarator *d, CType result)
{
    Parser *p = c->p;
    memset(d, 0, sizeof *d);
    d->type.result = qualification(c, result, 0);
    expect(p, "(");
    if (take(p, ")"))
        return;
    do {
        CType t;
        unsigned a = d->type.argc;
        if (a == MAX_ARGS)
            fail(p->loc, "too many C parameters", NULL);
        t = declarator(c, base_type(c, 0), d->params[a].name, 0);
        if (kind(c, t) == C_VOID) {
            if (a == 0 && !d->params[a].name[0] && take(p, ")"))
                return;
            fail(p->loc, "void must be the only parameter", NULL);
        }
        if (kind(c, t) == C_ARRAY)
            t = pointer(c, array_element(c, t));
        d->params[a].type = t;
        d->type.args[a] = qualification(c, t, 0);
        d->type.argc++;
    } while (take(p, ","));
    expect(p, ")");
}

static CType function_type(Frontend *c, const Prototype *sig)
{
    unsigned i;
    for (i = 0; i < c->function_type_count; ++i) {
        const Prototype *existing = &c->function_types[i];
        if (existing->result == sig->result && existing->argc == sig->argc &&
            !memcmp(existing->args, sig->args, sig->argc * sizeof *sig->args))
            return intern(c, C_FUNCTION, i, 0);
    }
    if (i == C_TYPES)
        fail(c->p->loc, "too many function prototypes", NULL);
    c->function_types[c->function_type_count++] = *sig;
    return intern(c, C_FUNCTION, i, 0);
}

static CType array_suffix(Frontend *c, CType base)
{
    unsigned dimensions[32], count = 0;
    Parser *p = c->p;
    while (take(p, "[")) {
        Location loc = p->loc;
        int64_t length = 0;
        if (count == sizeof dimensions / sizeof dimensions[0])
            fail(loc, "too many array dimensions", NULL);
        if (!take(p, "]")) {
            length = constant_expression(c, 1).value.integer;
            if (length <= 0 || length > MAX_GLOBAL_SIZE)
                fail(loc, "invalid array bound", NULL);
            expect(p, "]");
        } else if (count) {
            fail(loc, "inner array dimension must be complete", NULL);
        }
        dimensions[count++] = (unsigned)length;
    }
    while (count)
        base = intern_extent(c, C_ARRAY, base, dimensions[--count], 0);
    return base;
}

static CType declarator(Frontend *c, CType base, char id[NAME_SIZE], int required)
{
    Parser *p = c->p;
    CType t = declarator_type(c, base);
    if (take(p, "(")) {
        Declarator d;
        int qualified;
        expect(p, "*");
        qualified = take_qualifiers(p);
        if (required || identifier(p->text))
            name(p, id);
        expect(p, ")");
        if (is(c, "["))
            return qualification(c, pointer(c, array_suffix(c, t)), qualified);
        parameter_list(c, &d, t);
        return qualification(c, pointer(c, function_type(c, &d.type)), qualified);
    }
    if (required || identifier(p->text))
        name(p, id);
    return array_suffix(c, t);
}

static void method_parameters(Frontend *c, Declarator *decl, CType result, unsigned record,
                              Location loc)
{
    CType receiver;
    unsigned i;
    parameter_list(c, decl, result);
    if (c->unit && (!decl->type.argc || strcmp(decl->params[0].name, "self"))) {
        int readonly = take(c->p, "const");
        if (decl->type.argc == MAX_ARGS)
            fail(loc, "too many C parameters including self", NULL);
        receiver = intern(c, C_RECORD, record, readonly ? QUAL_CONST : 0);
        for (i = decl->type.argc; i; --i) {
            decl->type.args[i] = decl->type.args[i - 1];
            decl->params[i] = decl->params[i - 1];
        }
        decl->type.args[0] = pointer(c, receiver);
        decl->params[0].type = decl->type.args[0];
        strcpy(decl->params[0].name, "self");
        decl->type.argc++;
    } else {
        if (!decl->type.argc)
            fail(loc, "method requires an explicit receiver", NULL);
        receiver = pointed(c, decl->type.args[0], loc);
        if (kind(c, receiver) != C_RECORD || c->types[receiver].ref != record)
            fail(loc, "method receiver must point to its structure", NULL);
    }
    if (c->unit)
        for (i = 1; i < decl->type.argc; ++i)
            if (!strcmp(decl->params[i].name, "self"))
                fail(loc, "method parameter conflicts with self", NULL);
}

static void record_body(Frontend *c, Record *r, unsigned index)
{
    Parser *p = c->p;
    unsigned size = 0, align = 1, data_members = 0;
    if (r->complete || r->count)
        fail(p->loc, "duplicate structure definition", r->name);
    while (!take(p, "}")) {
        Location loc = p->loc;
        CType base;
        if (is(c, "_Static_assert")) {
            static_assertion(c);
            continue;
        }
        base = base_type(c, 0);
        do {
            Member *m;
            char id[NAME_SIZE];
            CType type = declarator(c, base, id, 1);
            if (member(r, id))
                fail(loc, "duplicate structure member", id);
            if (r->count == C_MEMBERS)
                fail(loc, "too many structure members", r->name);
            m = &r->members[r->count++];
            strcpy(m->name, id);
            m->type = type;
            m->method = -1;
            if (is(c, "(")) {
                Declarator decl;
                char symbol[NAME_SIZE];
                if (!r->name[0] || r->is_union)
                    fail(loc, "member methods require a named structure", id);
                method_parameters(c, &decl, type, index, loc);
                method_name(symbol, r->name, id, loc);
                m->method = add_function(c, loc, symbol, &decl.type);
                if (c->unit)
                    c->module->functions[m->method].internal = !r->public_layout;
            } else {
                unsigned field_align, field_size = layout(c, type, &field_align, loc);
                if (r->is_union) {
                    m->offset = 0;
                    if (field_size > size)
                        size = field_size;
                } else {
                    m->offset = rounded(size, field_align);
                    size = m->offset + field_size;
                }
                if (field_align > align)
                    align = field_align;
                data_members++;
                if (size > MAX_GLOBAL_SIZE)
                    fail(loc, "structure exceeds object size limit", r->name);
            }
        } while (take(p, ","));
        expect(p, ";");
    }
    if (!data_members)
        fail(p->loc, "structure requires at least one data member", r->name);
    r->size = rounded(size, align);
    r->alignment = align;
    r->complete = 1;
}

static CType enum_type(Frontend *c, int file_scope)
{
    Parser *p = c->p;
    char tag[NAME_SIZE] = {0};
    const SourceModule *imported = NULL;
    unsigned i = c->enum_count;
    Location loc = p->loc;
    if (!is(c, "{")) {
        char id[NAME_SIZE];
        imported = read_name(c, p, id);
        scoped_symbol(tag, imported ? imported : c->unit, id, loc);
        for (i = 0; i < c->enum_count && strcmp(tag, c->enums[i]); ++i)
            continue;
    }
    if (take(p, "{")) {
        int64_t n = 0;
        if (!file_scope || imported)
            fail(loc, "enum definitions must be at file scope in their owning module", tag);
        if (i < c->enum_count || i == C_RECORDS)
            fail(loc, "duplicate enum or too many enum types", tag);
        c->enum_exports[c->enum_count] = c->exporting != 0;
        strcpy(c->enums[c->enum_count++], tag);
        for (;;) {
            char id[NAME_SIZE], symbol[NAME_SIZE];
            Local *enumerator;
            loc = p->loc;
            name(p, id);
            scoped_symbol(symbol, c->unit, id, loc);
            if (ir_global(c->module, symbol) >= 0 || ir_function(c->module, symbol) >= 0)
                fail(loc, "enumerator conflicts with an ordinary identifier", id);
            if (take(p, "=")) {
                Expr e = constant_expression(c, 1);
                n = e.value.integer;
                if (n < 0 && unsigned_type(c, e.type))
                    fail(loc, "enumerator is outside the range of int", id);
            }
            if (n < INT32_MIN || n > INT32_MAX)
                fail(loc, "enumerator is outside the range of int", id);
            enumerator = local(c, id, rvalue(scalar(c, C_INT), integer(loc, n++)), 0, 0, loc);
            export_name(c, enumerator);
            if (!take(p, ",") || is(c, "}"))
                break;
        }
        expect(p, "}");
    } else if (i == c->enum_count || (imported && !c->enum_exports[i])) {
        fail(loc, "unknown enum tag", tag);
    }
    return intern(c, C_ENUM, i, 0);
}

static CKind integer_base(Frontend *c, int *qualified)
{
    Parser *p = c->p;
    Location loc = p->loc;
    unsigned longs = 0, shorts = 0, ints = 0, chars = 0, signs = 0, uns = 0;
    while (integer_specifier(p->text) || qualifier(p->text)) {
        if (take(p, "long"))
            ++longs;
        else if (take(p, "short"))
            ++shorts;
        else if (take(p, "int"))
            ++ints;
        else if (take(p, "char"))
            ++chars;
        else if (take(p, "signed"))
            ++signs;
        else if (take(p, "unsigned"))
            ++uns;
        else
            *qualified |= take_qualifiers(p);
    }
    if (longs > 2 || shorts > 1 || ints > 1 || chars > 1 || signs + uns > 1 ||
        (longs && shorts) || (chars && (longs || shorts || ints)))
        fail(loc, "invalid combination of C type specifiers", NULL);
    if (chars)
        return uns ? C_UCHAR : signs ? C_SCHAR : C_CHAR;
    if (shorts)
        return uns ? C_USHORT : C_SHORT;
    if (longs == 2)
        return uns ? C_ULLONG : C_LLONG;
    if (longs)
        return uns ? C_ULONG : C_LONG;
    return uns ? C_UINT : C_INT;
}

static CType base_type(Frontend *c, int file_scope)
{
    Parser *p = c->p;
    int qualified = take_qualifiers(p);
    CKind base;
    unsigned ref = 0, extent = 0;
    if (integer_specifier(p->text)) {
        base = integer_base(c, &qualified);
    } else if (take(p, "_Bool")) {
        base = C_BOOL;
    } else if (take(p, "void")) {
        base = C_VOID;
    } else if (take(p, "enum")) {
        CTypeInfo e = c->types[enum_type(c, file_scope)];
        base = e.kind;
        ref = e.ref;
    } else if (is(c, "struct") || is(c, "union")) {
        char tag[NAME_SIZE] = {0};
        const SourceModule *imported = NULL;
        Location loc = p->loc;
        int is_union = take(p, "union");
        int index;
        if (!is_union)
            expect(p, "struct");
        if (!is(c, "{")) {
            char id[NAME_SIZE];
            imported = read_name(c, p, id);
            scoped_symbol(tag, imported ? imported : c->unit, id, loc);
        }
        index = tag[0] ? tag_id(c, tag) : -1;
        if (imported && (index < 0 || !c->records[index].exported))
            fail(loc, "module does not export structure tag", tag);
        if (index < 0) {
            if (c->record_count == C_RECORDS)
                fail(p->loc, "too many structure types", tag);
            index = (int)c->record_count++;
            strcpy(c->records[index].name, tag);
            c->records[index].is_union = is_union;
            c->records[index].owner = c->unit;
        } else if (c->records[index].is_union != is_union) {
            fail(p->loc, "tag already names a different record kind", tag);
        }
        if (take(p, "{")) {
            if (imported)
                fail(loc, "cannot define an imported structure", tag);
            if (!file_scope && tag[0])
                fail(p->loc, "named structure definitions must be at file scope in this frontend", tag);
            if (file_scope && c->exporting)
                c->records[index].public_layout = 1;
            record_body(c, &c->records[index], (unsigned)index);
        }
        base = C_RECORD;
        ref = (unsigned)index;
    } else {
        char id[NAME_SIZE];
        Location loc = p->loc;
        const SourceModule *imported = read_name(c, p, id);
        const Local *alias = file_name(c, imported, id);
        CTypeInfo t;
        if (!alias || !alias->alias)
            fail(loc, "expected C type", id);
        t = c->types[alias->object.type];
        base = t.kind;
        ref = t.ref;
        extent = t.extent;
        qualified |= t.qualified;
    }
    qualified |= take_qualifiers(p);
    return intern_extent(c, base, ref, extent, qualified);
}

static Value named_value(Location loc, const char *name)
{
    Value v = {0};
    v.loc = loc;
    strcpy(v.name, name);
    return v;
}

static Value integer(Location loc, int64_t n)
{
    Value v = {0};
    v.loc = loc;
    v.integer = n;
    return v;
}

static Expr rvalue(CType type, Value value)
{
    return (Expr){type, value, 0};
}

static Expr decay(Frontend *c, Expr e)
{
    if (kind(c, e.type) == C_FUNCTION)
        e.type = pointer(c, e.type);
    else if (kind(c, e.type) == C_ARRAY) {
        e.type = pointer(c, array_element(c, e.type));
        e.lvalue = 0;
    }
    return e;
}

static Operation *append(Frontend *c, Location loc, Kind k)
{
    if (c->block < 0)
        fail(loc, "statement is unreachable in this frontend", NULL);
    return ir_append(c->fn, loc, k);
}

static Value result(Frontend *c, Operation *op, Type type)
{
    char id[NAME_SIZE];
    numbered(id, 'v', c->fn->definitions);
    op->result = ir_define(c->fn, op->loc, id, type, c->block, (int)c->fn->operations - 1);
    return named_value(op->loc, id);
}

static Expr object(Frontend *c, CType type, Location loc)
{
    unsigned align, size = layout(c, type, &align, loc);
    Operation *op;
    if (size > MAX_STACK_OBJECT)
        fail(loc, "local object exceeds the supported stack object size", NULL);
    op = append(c, loc, ALLOC);
    op->type = PTR;
    op->size = size;
    op->alignment = align;
    return (Expr){type, result(c, op, PTR), 1};
}

static Value load(Frontend *c, Expr e, Location loc)
{
    Operation *op;
    Type t = lower_type(c, e.type, loc);
    if (t == VOID)
        fail(loc, "void expression has no value", NULL);
    if (!e.lvalue)
        return e.value;
    op = append(c, loc, LOAD);
    layout(c, e.type, &op->alignment, loc);
    op->volatile_access = (c->types[e.type].qualified & QUAL_VOLATILE) != 0;
    op->type = t;
    if (character_type(c, e.type) || kind(c, e.type) == C_BOOL)
        strcpy(op->name, character_signed(c, e.type) ? "i8s" : "i8u");
    else if (kind(c, e.type) == C_SHORT || kind(c, e.type) == C_USHORT)
        strcpy(op->name, kind(c, e.type) == C_SHORT ? "i16s" : "i16u");
    op->args[0] = e.value;
    return result(c, op, t);
}

static void store(Frontend *c, Expr dest, Value value, Location loc)
{
    Operation *op = append(c, loc, STORE);
    layout(c, dest.type, &op->alignment, loc);
    op->volatile_access = (c->types[dest.type].qualified & QUAL_VOLATILE) != 0;
    op->type = lower_type(c, dest.type, loc);
    if (character_type(c, dest.type) || kind(c, dest.type) == C_BOOL)
        strcpy(op->name, "i8");
    else if (kind(c, dest.type) == C_SHORT || kind(c, dest.type) == C_USHORT)
        strcpy(op->name, "i16");
    op->args[0] = dest.value;
    op->args[1] = value;
}

static Value pointer_add(Frontend *c, Value address, Value offset, Location loc)
{
    Operation *op;
    if (!offset.name[0] && !offset.integer)
        return address;
    op = append(c, loc, PTRADD);
    op->type = PTR;
    strcpy(op->name, "add.wrap.i64");
    op->args[0] = address;
    op->args[1] = offset;
    return result(c, op, PTR);
}

static Expr field_object(Frontend *c, Expr parent, const Member *m, Location loc)
{
    CType t = m->type;
    if (c->types[parent.type].qualified)
        t = qualification(c, t, c->types[t].qualified | c->types[parent.type].qualified);
    return (Expr){t, pointer_add(c, parent.value, integer(loc, m->offset), loc), parent.lvalue};
}

static Expr array_object(Frontend *c, Expr parent, unsigned i, Location loc)
{
    CType t = array_element(c, parent.type);
    unsigned align, size = layout(c, t, &align, loc);
    return (Expr){t, pointer_add(c, parent.value, integer(loc, i * size), loc), parent.lvalue};
}

static int integer_type(Frontend *c, CType t)
{
    CKind k = kind(c, t);
    return k == C_INT || k == C_UINT || k == C_LONG || k == C_ULONG ||
           k == C_ENUM || k == C_BOOL || k == C_SHORT || k == C_USHORT ||
           k == C_LLONG || k == C_ULLONG || character_type(c, t);
}

static int unsigned_type(Frontend *c, CType t)
{
    CKind k = kind(c, t);
    return k == C_UINT || k == C_ULONG || k == C_ULLONG || k == C_USHORT;
}

static int null_constant(Frontend *c, Expr e)
{
    return integer_type(c, e.type) && !e.lvalue && !e.value.name[0] && !e.value.integer;
}

static CType common_pointer(Frontend *c, CType left, CType right, int relational, Location loc)
{
    CType a = pointed(c, left, loc), b = pointed(c, right, loc);
    CType plain_a = qualification(c, a, 0), plain_b = qualification(c, b, 0);
    int qualified = c->types[a].qualified | c->types[b].qualified;
    if (plain_a == plain_b &&
        (!relational || (kind(c, a) != C_VOID && kind(c, a) != C_FUNCTION)))
        return pointer(c, qualification(c, plain_a, qualified));
    if (!relational && (kind(c, a) == C_VOID || kind(c, b) == C_VOID) &&
        kind(c, a) != C_FUNCTION && kind(c, b) != C_FUNCTION)
        return pointer(c, qualification(c, scalar(c, C_VOID), qualified));
    fail(loc, "incompatible pointer operands", NULL);
}

static int pointer_assignable(Frontend *c, CType dest, CType from, Location loc)
{
    CType a = pointed(c, from, loc), b = pointed(c, dest, loc);
    return !(c->types[a].qualified & ~c->types[b].qualified) &&
           (qualification(c, a, 0) == qualification(c, b, 0) ||
            (kind(c, a) == C_VOID && kind(c, b) != C_FUNCTION) ||
            (kind(c, b) == C_VOID && kind(c, a) != C_FUNCTION));
}

static Value convert(Frontend *c, Expr expr, CType dest, Location loc)
{
    expr = decay(c, expr);
    CType from = qualification(c, expr.type, 0);
    dest = qualification(c, dest, 0);
    if (from == dest)
        return load(c, expr, loc);
    if (kind(c, dest) == C_BOOL && (integer_type(c, from) || kind(c, from) == C_POINTER)) {
        Value value = load(c, expr, loc);
        Operation *op = append(c, loc, COMPARE);
        op->type = lower_type(c, from, loc);
        strcpy(op->name, "ne");
        op->args[0] = value;
        op->args[1] = integer(loc, 0);
        return result(c, op, I32);
    }
    if (integer_type(c, from) && integer_type(c, dest)) {
        Value v = load(c, expr, loc);
        Type t = lower_type(c, dest, loc);
        Operation *op;
        if (lower_type(c, from, loc) != t) {
            op = append(c, loc, CAST);
            op->type = t;
            strcpy(op->name, t == I32 ? "trunc" : unsigned_type(c, from) ? "zext" : "sext");
            op->args[0] = v;
            v = result(c, op, t);
        }
        if (character_type(c, dest) || kind(c, dest) == C_SHORT || kind(c, dest) == C_USHORT) {
            op = append(c, loc, CAST);
            op->type = I32;
            if (character_type(c, dest))
                strcpy(op->name, character_signed(c, dest) ? "narrow.i8s" : "narrow.i8u");
            else
                strcpy(op->name, kind(c, dest) == C_SHORT ? "narrow.i16s" : "narrow.i16u");
            op->args[0] = v;
            v = result(c, op, I32);
        }
        return v;
    }
    if (kind(c, dest) == C_POINTER && kind(c, from) == C_POINTER &&
        pointer_assignable(c, dest, from, loc))
        return load(c, expr, loc);
    if (kind(c, dest) == C_POINTER && null_constant(c, expr))
        return expr.value;
    if (kind(c, dest) == C_POINTER && kind(c, from) == C_POINTER) {
        int discarded = c->types[pointed(c, from, loc)].qualified &
                        ~c->types[pointed(c, dest, loc)].qualified;
        if (discarded & QUAL_CONST)
            fail(loc, "discarded const qualifier", NULL);
        if (discarded & QUAL_VOLATILE)
            fail(loc, "discarded volatile qualifier", NULL);
    }
    fail(loc, "incompatible C types", NULL);
}

static unsigned block_new(Frontend *c, Location loc)
{
    unsigned i = c->fn->blocks;
    Block *b = ir_append_block(c->fn, loc);
    numbered(b->name, 'b', i);
    return i;
}

static void block_enter(Frontend *c, unsigned id)
{
    c->block = (int)id;
    c->fn->block[id].first = c->fn->operations;
}

static void block_end(Frontend *c)
{
    c->fn->block[c->block].end = c->fn->operations;
    c->block = -1;
}

static Operation *jump(Frontend *c, unsigned id, Location loc)
{
    Operation *op = append(c, loc, BR);
    strcpy(op->edges[0].label, c->fn->block[id].name);
    block_end(c);
    return op;
}

static void branch(Frontend *c, Expr test, unsigned yes, unsigned no, Location loc)
{
    test = decay(c, test);
    Value truth = load(c, test, loc);
    Operation *op = append(c, loc, CBR);
    op->type = lower_type(c, test.type, loc);
    op->args[0] = truth;
    strcpy(op->edges[0].label, c->fn->block[yes].name);
    strcpy(op->edges[1].label, c->fn->block[no].name);
    block_end(c);
}

static Expr assignment(Frontend *c);
static Expr expression(Frontend *c);
static void copy_object(Frontend *c, Expr dest, Expr source, Location loc);
static void discard(Frontend *c, Expr value, Location loc);

static int volatile_object(Frontend *c, CType type)
{
    CTypeInfo info = c->types[type];
    unsigned i;
    if (info.qualified & QUAL_VOLATILE)
        return 1;
    if (info.kind == C_ARRAY)
        return volatile_object(c, info.ref);
    if (info.kind == C_RECORD) {
        const Record *record = &c->records[info.ref];
        for (i = 0; i < record->count; ++i) {
            const Member *member = &record->members[i];
            if (member->method < 0 && volatile_object(c, member->type))
                return 1;
        }
    }
    return 0;
}

static Value call_argument(Frontend *c, Expr actual, CType type, Location loc)
{
    if (kind(c, type) != C_RECORD)
        return convert(c, actual, type, loc);
    if (qualification(c, actual.type, 0) != qualification(c, type, 0) || !actual.value.name[0])
        fail(loc, "by-value argument requires a compatible structure", NULL);
    if (volatile_object(c, actual.type)) {
        Expr temp = object(c, qualification(c, type, 0), loc);
        copy_object(c, temp, actual, loc);
        return temp.value;
    }
    return actual.value;
}

static Expr call(Frontend *c, const Prototype *sig, const char *symbol, const Expr *receiver,
                 const Value *callee, Location loc)
{
    Parser *p = c->p;
    Value args[MAX_ARGS];
    unsigned a = 0;
    Operation *op;
    Byval layout = {0};
    Expr dest;
    Type t;
    if (receiver)
        args[a++] = convert(c, *receiver, sig->args[0], loc);
    expect(p, "(");
    if (!take(p, ")")) {
        do {
            Expr actual;
            if (a == sig->argc)
                fail(p->loc, "too many function arguments", symbol);
            actual = assignment(c);
            args[a] = call_argument(c, actual, sig->args[a], loc);
            a++;
        } while (take(p, ","));
        expect(p, ")");
    }
    if (a != sig->argc)
        fail(loc, "too few function arguments", symbol);
    t = abi_type(c, sig->result, &layout, loc);
    if (layout.size)
        dest = object(c, sig->result, loc);
    op = append(c, loc, callee ? ICALL : CALL);
    op->return_layout = layout;
    op->type = t;
    op->argc = a;
    if (callee) {
        op->callee = *callee;
        for (a = 0; a < sig->argc; ++a)
            op->arg_types[a] = abi_type(c, sig->args[a], &op->arg_byval[a], loc);
    } else {
        strcpy(op->name, symbol);
    }
    memcpy(op->args, args, sig->argc * sizeof *args);
    if (layout.size) {
        op->destination = dest.value;
        dest.lvalue = AGGREGATE_TEMPORARY;
        return dest;
    }
    if (kind(c, sig->result) == C_BOOL || character_type(c, sig->result) ||
        kind(c, sig->result) == C_SHORT || kind(c, sig->result) == C_USHORT) {
        Value low = result(c, op, I32);
        op = append(c, loc, CAST);
        if (kind(c, sig->result) == C_SHORT || kind(c, sig->result) == C_USHORT)
            strcpy(op->name, kind(c, sig->result) == C_SHORT ? "narrow.i16s" : "narrow.i16u");
        else
            strcpy(op->name, character_signed(c, sig->result) ? "narrow.i8s" : "narrow.i8u");
        op->type = I32;
        op->args[0] = low;
    }
    return rvalue(sig->result, t == VOID ? integer(loc, 0) : result(c, op, t));
}

static Expr call_fn(Frontend *c, unsigned id, const Expr *receiver, Location loc)
{
    const Function *f = &c->module->functions[id];
    Expr e = call(c, &c->prototypes[id], f->name, receiver, NULL, loc);
    if (f->no_return) {
        append(c, loc, UNREACHABLE);
        block_end(c);
    }
    return e;
}

static Expr call_indirect(Frontend *c, Expr fn, Location loc)
{
    CType type = kind(c, fn.type) == C_FUNCTION ? fn.type : pointed(c, fn.type, loc);
    Value target;
    if (kind(c, type) != C_FUNCTION)
        fail(loc, "called pointer does not point to a function", NULL);
    target = load(c, fn, loc);
    return call(c, &c->function_types[c->types[type].ref], NULL, NULL, &target, loc);
}

static Expr global_expr(Frontend *c, unsigned index, Location loc)
{
    Global *g = &c->module->globals[index];
    Operation *op = append(c, loc, ADDRESS);
    op->type = PTR;
    strcpy(op->name, g->name);
    return (Expr){c->global_types[index], result(c, op, PTR), 1};
}

static int64_t signed_bits(uint64_t n)
{
    return n <= INT64_MAX ? (int64_t)n : -1 - (int64_t)(UINT64_MAX - n);
}

static unsigned char *string_bytes(Parser *p, unsigned *length)
{
    Location loc = p->loc;
    unsigned size = 0, capacity = 0;
    unsigned char *data = NULL;
    do {
        const unsigned char *s = (const unsigned char *)p->token_start + 1;
        const unsigned char *end = s + p->token_size - 2;
        while (s != end) {
            if (size == MAX_INITIALIZED_DATA - 1)
                fail(loc, "string literal exceeds size limit", NULL);
            if (size + 1 >= capacity) {
                capacity = capacity ? capacity * 2 : 32;
                data = host_resize(data, capacity);
            }
            data[size++] = (unsigned char)c_literal_byte(&s, end, p->loc);
        }
        next(p);
    } while (!strcmp(p->text, "\""));
    if (!data)
        data = host_resize(NULL, 1);
    data[size++] = 0;
    *length = size;
    return data;
}

static unsigned string_object(Frontend *c)
{
    Location loc = c->p->loc;
    unsigned size, index = c->module->global_count;
    unsigned char *data;
    Global *g;
    if (index == MAX_GLOBALS)
        fail(loc, "too many global objects for string literal", NULL);
    data = string_bytes(c->p, &size);
    g = &c->module->globals[c->module->global_count++];
    memset(g, 0, sizeof *g);
    strcpy(g->name, "ccx.string.");
    decimal(g->name + strlen(g->name), index);
    g->loc = loc;
    g->size = size;
    g->alignment = 1;
    g->storage = RODATA;
    g->internal = 1;
    g->initial = data;
    c->global_types[index] = intern_extent(c, C_ARRAY, scalar(c, C_CHAR), size, 0);
    return index;
}

static Expr string_literal(Frontend *c)
{
    Location loc = c->p->loc;
    unsigned index = string_object(c);
    return global_expr(c, index, loc);
}

static Expr integer_literal(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    int uns, wide;
    uint64_t bits = c_number(p, &uns, &wide);
    CKind k = wide == 2 ? (uns ? C_ULLONG : C_LLONG)
            : wide ? (uns ? C_ULONG : C_LONG) : (uns ? C_UINT : C_INT);
    int64_t n = !wide && bits > INT32_MAX ? (int64_t)bits - INT64_C(4294967296)
                                        : signed_bits(bits);
    return rvalue(scalar(c, k), integer(loc, n));
}

static uint64_t constant_bits(Frontend *c, Expr e)
{
    uint64_t n = (uint64_t)e.value.integer;
    return kind(c, e.type) == C_UINT ? n & UINT32_MAX : n;
}

static Expr constant_result(Frontend *c, CType type, uint64_t bits, Location loc)
{
    int64_t value;
    if (lower_type(c, type, loc) == I32) {
        bits &= UINT32_MAX;
        value = bits > INT32_MAX ? (int64_t)bits - INT64_C(4294967296) : (int64_t)bits;
    } else {
        value = signed_bits(bits);
    }
    return rvalue(type, integer(loc, value));
}

static int type_parenthesis(Frontend *c)
{
    Parser look = *c->p;
    return take(&look, "(") && type_token(c, &look);
}

static CType parenthesized_type(Frontend *c, Location loc)
{
    char unused[NAME_SIZE] = {0};
    CType t;
    expect(c->p, "(");
    t = declarator(c, base_type(c, 0), unused, 0);
    if (unused[0])
        fail(loc, "type name cannot declare an identifier", unused);
    expect(c->p, ")");
    return t;
}

static Expr unary(Frontend *c);

/* Parse and type-check an unevaluated operand before discarding the IR it produced. */
static CType unevaluated_type(Frontend *c, Location loc)
{
    Function *previous = c->fn, *f = previous;
    int active = c->block;
    Block saved = {0};
    unsigned operations, definitions, blocks;
    unsigned globals = c->module->global_count;
    int temporary = !f || active < 0;
    CType t;
    if (temporary) {
        f = host_resize(NULL, sizeof *f);
        memset(f, 0, sizeof *f);
        c->fn = f;
        block_enter(c, block_new(c, loc));
    } else if (active >= 0) {
        saved = f->block[active];
    }
    operations = f->operations;
    definitions = f->definitions;
    blocks = f->blocks;
    t = unary(c).type;
    while (c->module->global_count > globals) {
        Global *g = &c->module->globals[--c->module->global_count];
        host_resize(g->initial, 0);
        memset(g, 0, sizeof *g);
    }
    if (!temporary) {
        f->operations = operations;
        f->definitions = definitions;
        f->blocks = blocks;
        if (active >= 0)
            f->block[active] = saved;
    } else {
        ir_free_function(f);
        host_resize(f, 0);
        c->fn = previous;
    }
    c->block = active;
    return t;
}

static Expr size_of(Frontend *c, Location loc)
{
    CType t = type_parenthesis(c) ? parenthesized_type(c, loc) : unevaluated_type(c, loc);
    unsigned alignment, size;
    size = layout(c, t, &alignment, loc);
    return rvalue(scalar(c, C_ULONG), integer(loc, size));
}

static Expr alignment_of(Frontend *c, Location loc)
{
    CType type = parenthesized_type(c, loc);
    unsigned alignment;
    layout(c, type, &alignment, loc);
    return rvalue(scalar(c, C_ULONG), integer(loc, alignment));
}

static Expr offset_of(Frontend *c, Location loc)
{
    Parser *p = c->p;
    char unused[NAME_SIZE] = {0};
    unsigned offset = 0;
    CType type;
    expect(p, "(");
    type = declarator(c, base_type(c, 0), unused, 0);
    if (unused[0])
        fail(loc, "offsetof requires a type name", unused);
    expect(p, ",");
    for (;;) {
        Member *field;
        Record *record;
        char id[NAME_SIZE];
        if (kind(c, type) != C_RECORD)
            fail(loc, "offsetof requires a structure member", NULL);
        record = &c->records[c->types[type].ref];
        name(p, id);
        field = member(record, id);
        if (!complete_record(c, record) || !field || field->method >= 0)
            fail(loc, "offsetof requires a data member of a complete structure", id);
        offset += field->offset;
        type = field->type;
        while (take(p, "[")) {
            unsigned alignment, size;
            int64_t index;
            if (kind(c, type) != C_ARRAY)
                fail(loc, "offsetof subscript requires an array member", NULL);
            index = constant_expression(c, 1).value.integer;
            if (index < 0 || (uint64_t)index >= c->types[type].extent)
                fail(loc, "offsetof array index is out of bounds", NULL);
            type = array_element(c, type);
            size = layout(c, type, &alignment, loc);
            offset += (unsigned)index * size;
            expect(p, "]");
        }
        if (!take(p, "."))
            break;
    }
    expect(p, ")");
    return rvalue(scalar(c, C_ULONG), integer(loc, offset));
}

static Expr constant_unary(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    Expr result;
    if (c->constant_depth >= 64)
        fail(loc, "constant expression nesting limit reached", NULL);
    c->constant_depth++;
    if (take(p, "(")) {
        result = constant_expression(c, 1);
        expect(p, ")");
    } else if (is(c, "+") || is(c, "-") || is(c, "~") || is(c, "!")) {
        char op = p->text[0];
        uint64_t n;
        next(p);
        result = constant_unary(c);
        n = constant_bits(c, result);
        if (op == '-') {
            if (!unsigned_type(c, result.type) &&
                result.value.integer == (lower_type(c, result.type, loc) == I32 ? INT32_MIN : INT64_MIN))
                fail(loc, "signed overflow in constant expression", NULL);
            result = constant_result(c, result.type, UINT64_C(0) - n, loc);
        } else if (op == '~') {
            result = constant_result(c, result.type, ~n, loc);
        } else if (op == '!') {
            result = rvalue(scalar(c, C_INT), integer(loc, !n));
        }
    } else if (take(p, "sizeof")) {
        result = size_of(c, loc);
    } else if (take(p, "_Alignof")) {
        result = alignment_of(c, loc);
    } else if (take(p, "__builtin_offsetof")) {
        result = offset_of(c, loc);
    } else if (p->text[0] == '\'') {
        result = rvalue(scalar(c, C_INT), integer(loc, c_character_constant(p, (int)c->target->char_signed)));
    } else if (p->text[0] >= '0' && p->text[0] <= '9') {
        result = integer_literal(c);
    } else {
        char id[NAME_SIZE];
        const SourceModule *imported = read_name(c, p, id);
        const Local *entry = file_name(c, imported, id);
        if (!entry || entry->alias || entry->object.lvalue || entry->object.value.name[0])
            fail(loc, "expected integer constant expression", id);
        result = entry->object;
    }
    c->constant_depth--;
    return result;
}

static int constant_precedence(const char *name)
{
    if (!strcmp(name, "|")) return 1;
    if (!strcmp(name, "^")) return 2;
    if (!strcmp(name, "&")) return 3;
    if (!strcmp(name, "==") || !strcmp(name, "!=")) return 4;
    if (!strcmp(name, "<") || !strcmp(name, ">") || !strcmp(name, "<=") || !strcmp(name, ">=")) return 5;
    if (!strcmp(name, "<<") || !strcmp(name, ">>")) return 6;
    if (!strcmp(name, "+") || !strcmp(name, "-")) return 7;
    if (!strcmp(name, "*") || !strcmp(name, "/") || !strcmp(name, "%")) return 8;
    return 0;
}

static int64_t constant_signed_op(char op, int64_t a, int64_t b, int wide, Location loc)
{
    int64_t low = wide ? INT64_MIN : INT32_MIN;
    int64_t high = wide ? INT64_MAX : INT32_MAX;
    switch (op) {
    case '+':
        if ((b > 0 && a > high - b) || (b < 0 && a < low - b))
            break;
        return a + b;
    case '-':
        if ((b < 0 && a > high + b) || (b > 0 && a < low + b))
            break;
        return a - b;
    case '*':
        if ((a > 0 && (b > high / a || b < low / a)) ||
            (a < 0 && ((b > 0 && a < low / b) || (b < 0 && a < high / b))))
            break;
        return a * b;
    default:
        if (!b)
            fail(loc, "division by zero in constant expression", NULL);
        if (a == low && b == -1)
            break;
        return op == '/' ? a / b : a % b;
    }
    fail(loc, "signed overflow in constant expression", NULL);
}

static Expr constant_operation(Frontend *c, Expr left, Expr right, char op, Location loc)
{
    CType t = op == '<' || op == '>' ? left.type : promoted(c, left.type, right.type);
    uint64_t a = constant_bits(c, left), b = constant_bits(c, right), value;
    int wide = lower_type(c, t, loc) == I64;
    int uns = unsigned_type(c, t);
    if (op == '<' || op == '>') {
        if (b >= (wide ? 64u : 32u))
            fail(loc, "invalid shift count in constant expression", NULL);
        if (op == '<') {
            uint64_t max = wide ? (uint64_t)INT64_MAX : INT32_MAX;
            if (!uns && a > (max >> b))
                fail(loc, "invalid signed shift in constant expression", NULL);
            value = a << b;
        } else {
            value = a >> b;
            if (b && !uns && left.value.integer < 0)
                value |= UINT64_MAX << (64 - b);
        }
    } else if (op == '|' || op == '^' || op == '&') {
        value = op == '|' ? a | b : op == '^' ? a ^ b : a & b;
    } else if (!uns) {
        value = (uint64_t)constant_signed_op(op, signed_bits(a), signed_bits(b), wide, loc);
    } else {
        if (!wide) {
            a &= UINT32_MAX;
            b &= UINT32_MAX;
        }
        if ((op == '/' || op == '%') && !b)
            fail(loc, "division by zero in constant expression", NULL);
        value = op == '+' ? a + b : op == '-' ? a - b : op == '*' ? a * b :
                op == '/' ? a / b : a % b;
    }
    return constant_result(c, t, value, loc);
}

static Expr constant_compare(Frontend *c, Expr left, Expr right, const char *op, Location loc)
{
    CType t = promoted(c, left.type, right.type);
    uint64_t a = constant_bits(c, left), b = constant_bits(c, right);
    int uns = unsigned_type(c, t);
    int result_value;
    if (uns && lower_type(c, t, loc) == I32) {
        a &= UINT32_MAX;
        b &= UINT32_MAX;
    }
    if (*op == '=' || *op == '!') {
        result_value = *op == '=' ? a == b : a != b;
    } else {
        if (*op == '<')
            result_value = uns ? a < b : signed_bits(a) < signed_bits(b);
        else
            result_value = uns ? a > b : signed_bits(a) > signed_bits(b);
        if (op[1] == '=' && a == b)
            result_value = 1;
    }
    return rvalue(scalar(c, C_INT), integer(loc, result_value));
}

static Expr constant_expression(Frontend *c, int minimum)
{
    Expr e = constant_unary(c);
    Parser *p = c->p;
    int binding;
    while ((binding = constant_precedence(p->text)) >= minimum) {
        Location loc = p->loc;
        char op[3];
        Expr right;
        strcpy(op, p->text);
        next(p);
        right = constant_expression(c, binding + 1);
        e = binding == 4 || binding == 5 ? constant_compare(c, e, right, op, loc)
                                        : constant_operation(c, e, right, *op, loc);
    }
    return e;
}

static void static_assertion(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    Expr check;
    unsigned size;
    unsigned char *message;
    expect(p, "_Static_assert");
    expect(p, "(");
    check = constant_expression(c, 1);
    expect(p, ",");
    if (!is(c, "\""))
        fail(loc, "static assertion requires a string literal", NULL);
    message = string_bytes(p, &size);
    expect(p, ")");
    expect(p, ";");
    if (!check.value.integer)
        fail(loc, "static assertion failed", (const char *)message);
    host_resize(message, 0);
}

static Expr primary(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    if (take(p, "(")) {
        Expr e = expression(c);
        expect(p, ")");
        return e;
    }
    if (take(p, "__builtin_offsetof"))
        return offset_of(c, loc);
    if (identifier(p->text)) {
        char id[NAME_SIZE], symbol[NAME_SIZE];
        const SourceModule *imported = read_name(c, p, id);
        const SourceModule *unit = imported ? imported : c->unit;
        const Local *entry = file_name(c, imported, id);
        int f;
        if (entry) {
            if (entry->alias)
                fail(loc, "typedef name is not an expression", id);
            if (entry->global_index >= 0)
                return global_expr(c, (unsigned)entry->global_index, loc);
            return entry->object;
        }
        object_symbol(c, symbol, unit, id, loc);
        f = ir_global(c->module, symbol);
        if (f >= 0 && accessible_symbol(c, imported, id, c->global_exports[f]))
            return global_expr(c, (unsigned)f, loc);
        function_symbol(c, symbol, unit, id, loc);
        f = ir_function(c->module, symbol);
        if (f >= 0 && accessible_symbol(c, imported, id, c->function_exports[f])) {
            Operation *op;
            if (is(c, "("))
                return call_fn(c, (unsigned)f, NULL, loc);
            op = append(c, loc, ADDRESS);
            op->type = PTR;
            strcpy(op->name, symbol);
            return rvalue(function_type(c, &c->prototypes[f]), result(c, op, PTR));
        }
        fail(loc, imported ? "module does not export identifier" : "unknown C identifier", id);
    }
    if (p->text[0] >= '0' && p->text[0] <= '9')
        return integer_literal(c);
    if (p->text[0] == '\'')
        return rvalue(scalar(c, C_INT), integer(loc, c_character_constant(p, (int)c->target->char_signed)));
    if (is(c, "\""))
        return string_literal(c);
    fail(loc, "expected C expression", p->text);
}

static Expr pointer_arithmetic(Frontend *c, Expr base, Expr offset, int subtract, Location loc);
static Expr arithmetic(Frontend *c, Expr left, Expr right, const char *symbol, Location loc);
static int modifiable(Frontend *c, CType type);

static Expr increment(Frontend *c, Expr dest, int subtract, int postfix, Location loc)
{
    Expr old, one, new_value;
    Value updated;
    if (dest.lvalue != LVALUE || !modifiable(c, dest.type) ||
        (!integer_type(c, dest.type) && kind(c, dest.type) != C_POINTER))
        fail(loc, "increment requires a modifiable integer or pointer object", NULL);
    old = rvalue(dest.type, load(c, dest, loc));
    one = rvalue(scalar(c, C_INT), integer(loc, 1));
    new_value = arithmetic(c, old, one, subtract ? "-" : "+", loc);
    updated = convert(c, new_value, dest.type, loc);
    store(c, dest, updated, loc);
    return postfix ? old : rvalue(dest.type, updated);
}

static Expr postfix_tail(Frontend *c, Expr base)
{
    Parser *p = c->p;
    while (is(c, ".") || is(c, "->") || is(c, "(") || is(c, "[") ||
           is(c, "++") || is(c, "--")) {
        Location loc = p->loc;
        int arrow;
        char id[NAME_SIZE];
        Member *m;
        Record *r;
        if (is(c, "++") || is(c, "--")) {
            int subtract = p->text[0] == '-';
            next(p);
            base = increment(c, base, subtract, 1, loc);
            continue;
        }
        if (is(c, "(")) {
            base = call_indirect(c, base, loc);
            continue;
        }
        if (take(p, "[")) {
            Expr index = expression(c);
            Expr address;
            expect(p, "]");
            address = pointer_arithmetic(c, base, index, 0, loc);
            base = (Expr){pointed(c, address.type, loc), address.value, 1};
            continue;
        }
        arrow = take(p, "->");
        if (arrow) {
            base = decay(c, base);
            CType inner = pointed(c, base.type, loc);
            base = (Expr){inner, load(c, base, loc), 1};
        } else {
            expect(p, ".");
        }
        if (kind(c, base.type) != C_RECORD || !base.lvalue)
            fail(loc, "member access requires an addressable structure", NULL);
        name(p, id);
        r = &c->records[c->types[base.type].ref];
        if (!complete_record(c, r))
            fail(loc, "incomplete structure type", r->name);
        m = member(r, id);
        if (!m)
            fail(loc, "unknown structure member", id);
        if (m->method >= 0) {
            Expr receiver = rvalue(pointer(c, base.type), base.value);
            if (!is(c, "("))
                fail(loc, "method must be called", id);
            base = call_fn(c, (unsigned)m->method, &receiver, loc);
        } else {
            base = field_object(c, base, m, loc);
        }
    }
    return base;
}

static Expr compute(Frontend *c, Kind k, const char *name, CType t,
                    Value a, Value b, Location loc)
{
    Operation *op = append(c, loc, k);
    Type ir_type = lower_type(c, t, loc), out = k == COMPARE ? I32 : ir_type;
    op->type = ir_type;
    strcpy(op->name, name);
    op->args[0] = a;
    op->args[1] = b;
    return rvalue(k == COMPARE ? scalar(c, C_INT) : t, result(c, op, out));
}

static Expr pointer_arithmetic(Frontend *c, Expr base, Expr offset, int subtract, Location loc)
{
    CType wide = scalar(c, C_LONG);
    Value address, index;
    unsigned align, size;
    base = decay(c, base);
    offset = decay(c, offset);
    if (!subtract && integer_type(c, base.type)) {
        Expr saved = base;
        base = offset;
        offset = saved;
    }
    if (kind(c, base.type) != C_POINTER || !integer_type(c, offset.type))
        fail(loc, "pointer arithmetic requires a pointer and an integer", NULL);
    size = layout(c, pointed(c, base.type, loc), &align, loc);
    address = load(c, base, loc);
    index = convert(c, offset, wide, loc);
    if (size != 1)
        index = compute(c, BINARY, "mul.wrap.i64", wide, index, integer(loc, size), loc).value;
    if (subtract)
        index = compute(c, BINARY, "sub.wrap.i64", wide, integer(loc, 0), index, loc).value;
    return rvalue(base.type, pointer_add(c, address, index, loc));
}

static void initialize(Frontend *c, Expr dest, Location loc);

static Expr explicit_cast(Frontend *c, CType dest, Expr source, Location loc)
{
    CKind from, to = kind(c, dest);
    Value v;
    Operation *op;
    source = decay(c, source);
    from = kind(c, source.type);
    if (to == C_VOID) {
        discard(c, source, loc);
        return rvalue(dest, integer(loc, 0));
    }
    if (from == C_POINTER && to == C_POINTER)
        return rvalue(dest, load(c, source, loc));
    if (from == C_POINTER && integer_type(c, dest)) {
        CType wide = scalar(c, C_ULONG);
        v = load(c, source, loc);
        op = append(c, loc, CAST);
        strcpy(op->name, "ptrtoint");
        op->type = I64;
        op->args[0] = v;
        source = rvalue(wide, result(c, op, I64));
    } else if (to == C_POINTER && integer_type(c, source.type)) {
        v = convert(c, source, scalar(c, C_ULONG), loc);
        op = append(c, loc, CAST);
        strcpy(op->name, "inttoptr");
        op->type = PTR;
        op->args[0] = v;
        return rvalue(dest, result(c, op, PTR));
    }
    if (!integer_type(c, source.type) || !integer_type(c, dest))
        fail(loc, "unsupported scalar cast", NULL);
    return rvalue(dest, convert(c, source, dest, loc));
}

static Expr unary(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    if (take(p, "sizeof"))
        return size_of(c, loc);
    if (take(p, "_Alignof"))
        return alignment_of(c, loc);
    if (type_parenthesis(c)) {
        CType t = parenthesized_type(c, loc);
        if (is(c, "{")) {
            Expr dest = object(c, t, loc);
            initialize(c, dest, loc);
            return postfix_tail(c, dest);
        }
        return explicit_cast(c, t, unary(c), loc);
    }
    if (take(p, "&")) {
        Expr e = unary(c);
        if (e.lvalue != LVALUE && kind(c, e.type) != C_FUNCTION)
            fail(loc, "address-of requires an lvalue", NULL);
        return rvalue(pointer(c, e.type), e.value);
    }
    if (take(p, "*")) {
        Expr e = decay(c, unary(c));
        CType t = kind(c, e.type) == C_FUNCTION ? e.type : pointed(c, e.type, loc);
        return (Expr){t, load(c, e, loc), kind(c, t) != C_FUNCTION};
    }
    if (take(p, "!")) {
        Expr e = decay(c, unary(c));
        return compute(c, COMPARE, "eq", e.type, load(c, e, loc), integer(loc, 0), loc);
    }
    if (is(c, "++") || is(c, "--")) {
        int subtract = p->text[0] == '-';
        next(p);
        return increment(c, unary(c), subtract, 0, loc);
    }
    if (is(c, "-") || is(c, "+") || is(c, "~")) {
        char symbol = p->text[0];
        Expr e;
        Value v;
        next(p);
        e = unary(c);
        if (!integer_type(c, e.type))
            fail(loc, "unary arithmetic requires an integer", NULL);
        v = load(c, e, loc);
        e.type = promoted(c, e.type, scalar(c, C_INT));
        if (symbol == '+')
            return rvalue(e.type, v);
        if (symbol == '~')
            return compute(c, BINARY, lower_type(c, e.type, loc) == I32 ? "xor.i32" : "xor.i64",
                           e.type, v, integer(loc, -1), loc);
        return compute(c, BINARY, lower_type(c, e.type, loc) == I32 ? "sub.wrap.i32" : "sub.wrap.i64",
                       e.type, integer(loc, 0), v, loc);
    }
    return postfix_tail(c, primary(c));
}

enum {
    PREC_LOGICAL_OR = 1, PREC_LOGICAL_AND, PREC_BIT_OR, PREC_BIT_XOR, PREC_BIT_AND,
    PREC_EQUALITY, PREC_RELATIONAL, PREC_SHIFT, PREC_ADDITIVE, PREC_MULTIPLICATIVE
};

static int precedence(const char *op)
{
    if (!strcmp(op, "||")) return PREC_LOGICAL_OR;
    if (!strcmp(op, "&&")) return PREC_LOGICAL_AND;
    if (!strcmp(op, "|")) return PREC_BIT_OR;
    if (!strcmp(op, "^")) return PREC_BIT_XOR;
    if (!strcmp(op, "&")) return PREC_BIT_AND;
    if (!strcmp(op, "==") || !strcmp(op, "!=")) return PREC_EQUALITY;
    if (!strcmp(op, "<") || !strcmp(op, ">") || !strcmp(op, "<=") || !strcmp(op, ">="))
        return PREC_RELATIONAL;
    if (!strcmp(op, "<<") || !strcmp(op, ">>")) return PREC_SHIFT;
    if (!strcmp(op, "+") || !strcmp(op, "-")) return PREC_ADDITIVE;
    if (!strcmp(op, "*") || !strcmp(op, "/") || !strcmp(op, "%")) return PREC_MULTIPLICATIVE;
    return 0;
}

static CType promoted(Frontend *c, CType a, CType b)
{
    CKind x = kind(c, a), y = kind(c, b);
    if (x == C_ULLONG || y == C_ULLONG)
        return scalar(c, C_ULLONG);
    if (x == C_LLONG || y == C_LLONG)
        return scalar(c, x == C_ULONG || y == C_ULONG ? C_ULLONG : C_LLONG);
    if (x == C_ULONG || y == C_ULONG)
        return scalar(c, C_ULONG);
    if (x == C_LONG || y == C_LONG)
        return scalar(c, C_LONG);
    return scalar(c, x == C_UINT || y == C_UINT ? C_UINT : C_INT);
}

static Expr arithmetic(Frontend *c, Expr left, Expr right, const char *symbol, Location loc)
{
    char oper = *symbol;
    CType t = promoted(c, left.type, oper == '<' || oper == '>' ? scalar(c, C_INT) : right.type);
    char opcode[NAME_SIZE];
    Value a, b;
    left = decay(c, left);
    right = decay(c, right);
    if (*symbol == '-' && kind(c, left.type) == C_POINTER && kind(c, right.type) == C_POINTER) {
        CType lt = qualification(c, pointed(c, left.type, loc), 0);
        CType rt = qualification(c, pointed(c, right.type, loc), 0);
        CType wide = scalar(c, C_LONG);
        unsigned align, bytes = layout(c, lt, &align, loc);
        Expr distance;
        if (lt != rt)
            fail(loc, "pointer subtraction requires compatible element types", NULL);
        a = load(c, left, loc);
        b = load(c, right, loc);
        distance = compute(c, PTRDIFF, "sub.wrap.i64", wide, a, b, loc);
        return bytes == 1 ? distance :
               compute(c, BINARY, "div.s.i64", wide, distance.value, integer(loc, bytes), loc);
    }
    if ((*symbol == '+' || *symbol == '-') &&
        (kind(c, left.type) == C_POINTER || kind(c, right.type) == C_POINTER ||
         kind(c, left.type) == C_ARRAY || kind(c, right.type) == C_ARRAY))
        return pointer_arithmetic(c, left, right, *symbol == '-', loc);
    if (!integer_type(c, left.type) || !integer_type(c, right.type))
        fail(loc, "arithmetic requires integer operands", symbol);
    switch (oper) {
    case '+': strcpy(opcode, "add.wrap."); break;
    case '-': strcpy(opcode, "sub.wrap."); break;
    case '*': strcpy(opcode, "mul.wrap."); break;
    case '/': strcpy(opcode, unsigned_type(c, t) ? "div.u." : "div.s."); break;
    case '%': strcpy(opcode, unsigned_type(c, t) ? "rem.u." : "rem.s."); break;
    case '&': strcpy(opcode, "and."); break;
    case '^': strcpy(opcode, "xor."); break;
    case '|': strcpy(opcode, "or."); break;
    case '<': strcpy(opcode, "shl."); break;
    case '>': strcpy(opcode, unsigned_type(c, t) ? "shr.u." : "shr.s."); break;
    default: fail(loc, "unsupported arithmetic operator", symbol);
    }
    strcat(opcode, ir_type_name(lower_type(c, t, loc)));
    a = convert(c, left, t, loc);
    b = convert(c, right, t, loc);
    return compute(c, BINARY, opcode, t, a, b, loc);
}

static Expr comparison(Frontend *c, Expr left, Expr right, const char *symbol, Location loc)
{
    int equality = *symbol == '=' || *symbol == '!';
    CType t;
    Value a, b;
    Expr answer;
    left = decay(c, left);
    right = decay(c, right);
    if (integer_type(c, left.type) && integer_type(c, right.type))
        t = promoted(c, left.type, right.type);
    else if (kind(c, left.type) == C_POINTER && kind(c, right.type) == C_POINTER)
        t = common_pointer(c, left.type, right.type, !equality, loc);
    else if (equality && kind(c, left.type) == C_POINTER)
        t = left.type;
    else if (equality && kind(c, right.type) == C_POINTER)
        t = right.type;
    else
        fail(loc, "unsupported comparison operand types", symbol);
    a = convert(c, left, t, loc);
    b = convert(c, right, t, loc);
    if (equality)
        return compute(c, COMPARE, *symbol == '=' ? "eq" : "ne", t, a, b, loc);
    if (!strcmp(symbol, ">") || !strcmp(symbol, "<=")) {
        Value saved = a;
        a = b;
        b = saved;
    }
    answer = compute(c, COMPARE, kind(c, t) == C_POINTER || unsigned_type(c, t) ? "lt.u" : "lt.s",
                     t, a, b, loc);
    if (symbol[1] == '=')
        answer = compute(c, COMPARE, "eq", answer.type, answer.value, integer(loc, 0), loc);
    return answer;
}

static Expr merge(Frontend *c, unsigned id, CType type, Location loc)
{
    char value[NAME_SIZE];
    Block *block = &c->fn->block[id];
    numbered(value, 'v', c->fn->definitions);
    block->argc = 1;
    int aggregate = kind(c, type) == C_RECORD;
    block->param_base = ir_define(c->fn, loc, value, aggregate ? PTR : lower_type(c, type, loc), (int)id, -1);
    block_enter(c, id);
    return (Expr){type, named_value(loc, value), aggregate ? AGGREGATE_TEMPORARY : 0};
}

static void jump_value(Frontend *c, unsigned id, Value v, Location loc)
{
    Operation *op = jump(c, id, loc);
    op->edges[0].argc = 1;
    op->edges[0].args[0] = v;
}

static Expr binary_expr(Frontend *c, int minimum)
{
    Expr left = unary(c);
    Parser *p = c->p;
    int power;
    while ((power = precedence(p->text)) >= minimum) {
        Location loc = p->loc;
        char symbol[NAME_SIZE];
        Expr right;
        strcpy(symbol, p->text);
        next(p);
        if (power <= PREC_LOGICAL_AND) {
            unsigned eval = block_new(c, loc), shortcut = block_new(c, loc), join = block_new(c, loc);
            int disjunction = *symbol == '|';
            branch(c, left, disjunction ? shortcut : eval, disjunction ? eval : shortcut, loc);
            block_enter(c, shortcut);
            jump_value(c, join, integer(loc, disjunction), loc);
            block_enter(c, eval);
            right = decay(c, binary_expr(c, power + 1));
            right = compute(c, COMPARE, "ne", right.type, load(c, right, loc), integer(loc, 0), loc);
            jump_value(c, join, right.value, loc);
            left = merge(c, join, scalar(c, C_INT), loc);
        } else {
            right = binary_expr(c, power + 1);
            left = power == PREC_EQUALITY || power == PREC_RELATIONAL
                 ? comparison(c, left, right, symbol, loc) : arithmetic(c, left, right, symbol, loc);
        }
    }
    return left;
}

static CType conditional_type(Frontend *c, Expr yes, Expr no, Location loc)
{
    CKind a = kind(c, yes.type), b = kind(c, no.type);
    if (integer_type(c, yes.type) && integer_type(c, no.type))
        return promoted(c, yes.type, no.type);
    if (a == C_VOID && b == C_VOID)
        return scalar(c, C_VOID);
    if (a == C_RECORD && qualification(c, yes.type, 0) == qualification(c, no.type, 0))
        return qualification(c, yes.type, 0);
    if (a == C_POINTER && b == C_POINTER)
        return common_pointer(c, yes.type, no.type, 0, loc);
    if (a == C_POINTER && null_constant(c, no))
        return qualification(c, yes.type, 0);
    if (b == C_POINTER && null_constant(c, yes))
        return qualification(c, no.type, 0);
    fail(loc, "unsupported conditional operands", NULL);
}

static void conditional_result(Frontend *c, Expr value, CType type, unsigned join, Location loc)
{
    if (kind(c, type) == C_VOID)
        jump(c, join, loc);
    else
        jump_value(c, join, call_argument(c, value, type, loc), loc);
}

static Expr conditional(Frontend *c)
{
    Expr test = binary_expr(c, 1);
    Location loc = c->p->loc;
    if (take(c->p, "?")) {
        unsigned yes = block_new(c, loc), no = block_new(c, loc), join;
        int convert_yes = -1;
        Expr first, second;
        CType t;
        branch(c, test, yes, no, loc);
        block_enter(c, yes);
        first = decay(c, expression(c));
        expect(c->p, ":");
        if (c->block >= 0) {
            convert_yes = (int)block_new(c, loc);
            jump(c, (unsigned)convert_yes, loc);
        }
        block_enter(c, no);
        second = decay(c, conditional(c));
        t = conditional_type(c, first, second, loc);
        if (c->block < 0 && convert_yes < 0)
            return rvalue(t, integer(loc, 0));
        join = block_new(c, loc);
        if (c->block >= 0)
            conditional_result(c, second, t, join, loc);
        if (convert_yes >= 0) {
            block_enter(c, (unsigned)convert_yes);
            conditional_result(c, first, t, join, loc);
        }
        if (kind(c, t) != C_VOID)
            return merge(c, join, t, loc);
        block_enter(c, join);
        return rvalue(t, integer(loc, 0));
    }
    return test;
}

static void copy_bytes(Frontend *c, Expr dest, Expr source, unsigned size, Location loc)
{
    CType byte = scalar(c, C_UCHAR), wide = scalar(c, C_ULONG);
    unsigned loop = block_new(c, loc), step = block_new(c, loc), end = block_new(c, loc);
    Expr offset, next_offset, test, from, to;
    jump_value(c, loop, integer(loc, 0), loc);
    offset = merge(c, loop, wide, loc);
    from = (Expr){qualification(c, byte, volatile_object(c, source.type) ? QUAL_VOLATILE : 0),
                  pointer_add(c, source.value, offset.value, loc), LVALUE};
    to = (Expr){qualification(c, byte, volatile_object(c, dest.type) ? QUAL_VOLATILE : 0),
                pointer_add(c, dest.value, offset.value, loc), LVALUE};
    store(c, to, load(c, from, loc), loc);
    next_offset = compute(c, BINARY, "add.wrap.i64", wide, offset.value, integer(loc, 1), loc);
    test = compute(c, COMPARE, "eq", wide, next_offset.value, integer(loc, size), loc);
    branch(c, test, end, step, loc);
    block_enter(c, step);
    jump_value(c, loop, next_offset.value, loc);
    block_enter(c, end);
}

static void copy_object(Frontend *c, Expr dest, Expr source, Location loc)
{
    CKind k = kind(c, dest.type);
    if (k == C_RECORD || k == C_ARRAY) {
        unsigned i, alignment, size;
        if (qualification(c, dest.type, 0) != qualification(c, source.type, 0) || !source.lvalue)
            fail(loc, "aggregate copy requires a compatible object", NULL);
        size = layout(c, dest.type, &alignment, loc);
        if (size >= 64 || (k == C_RECORD && c->records[c->types[dest.type].ref].is_union)) {
            copy_bytes(c, dest, source, size, loc);
            return;
        }
        if (k == C_ARRAY) {
            for (i = 0; i < c->types[dest.type].extent; ++i)
                copy_object(c, array_object(c, dest, i, loc), array_object(c, source, i, loc), loc);
        } else {
            Record *r = &c->records[c->types[dest.type].ref];
            for (i = 0; i < r->count; ++i) {
                Member *m = &r->members[i];
                if (m->method < 0)
                    copy_object(c, field_object(c, dest, m, loc), field_object(c, source, m, loc), loc);
            }
        }
    } else {
        Value v = convert(c, source, dest.type, loc);
        store(c, dest, v, loc);
    }
}

static void discard(Frontend *c, Expr value, Location loc)
{
    CKind k = kind(c, value.type);
    if (value.lvalue != LVALUE || k == C_ARRAY || !volatile_object(c, value.type))
        return;
    if (k == C_RECORD) {
        Expr temp = object(c, qualification(c, value.type, 0), loc);
        copy_object(c, temp, value, loc);
    } else {
        load(c, value, loc);
    }
}

static int modifiable(Frontend *c, CType type)
{
    const CTypeInfo info = c->types[type];
    unsigned i;
    if (info.qualified & QUAL_CONST)
        return 0;
    if (info.kind == C_ARRAY)
        return modifiable(c, info.ref);
    if (info.kind == C_RECORD) {
        const Record *r = &c->records[info.ref];
        if (!r->complete)
            return 0;
        for (i = 0; i < r->count; ++i) {
            const Member *m = &r->members[i];
            if (m->method < 0 && !modifiable(c, m->type))
                return 0;
        }
    }
    return info.kind != C_VOID;
}

static Expr assignment(Frontend *c)
{
    Expr lhs = conditional(c), rhs;
    Location loc = c->p->loc;
    const char *token = c->p->text;
    size_t length = strlen(token);
    char symbol[3] = {0};
    Value v;
    if (!take(c->p, "=")) {
        if (length < 2 || length > 3 || token[length - 1] != '=')
            return lhs;
        memcpy(symbol, token, length - 1);
        if (!precedence(symbol) || !strcmp(symbol, "<") || !strcmp(symbol, ">"))
            return lhs;
        next(c->p);
    }
    if (lhs.lvalue != LVALUE || kind(c, lhs.type) == C_ARRAY || !modifiable(c, lhs.type))
        fail(loc, "assignment requires a modifiable lvalue", NULL);
    rhs = assignment(c);
    if (symbol[0])
        rhs = arithmetic(c, lhs, rhs, symbol, loc);
    if (kind(c, lhs.type) == C_RECORD) {
        copy_object(c, lhs, rhs, loc);
        return (Expr){lhs.type, lhs.value, AGGREGATE_TEMPORARY};
    }
    v = convert(c, rhs, lhs.type, loc);
    store(c, lhs, v, loc);
    return rvalue(lhs.type, v);
}

static Expr expression(Frontend *c)
{
    Expr e = assignment(c);
    if (is(c, ",")) {
        do {
            Location loc = c->p->loc;
            next(c->p);
            discard(c, e, loc);
            e = assignment(c);
        } while (is(c, ","));
        e = decay(c, e);
        if (e.lvalue && kind(c, e.type) == C_RECORD)
            e.lvalue = AGGREGATE_TEMPORARY;
        else if (e.lvalue)
            e = rvalue(qualification(c, e.type, 0), load(c, e, c->p->loc));
    }
    return e;
}

static void clear_bytes(Frontend *c, Expr dest, unsigned size, Location loc)
{
    CType byte = qualification(c, scalar(c, C_UCHAR), volatile_object(c, dest.type) ? QUAL_VOLATILE : 0);
    CType address = pointer(c, byte);
    Value limit = pointer_add(c, dest.value, integer(loc, size), loc), next_byte;
    unsigned loop = block_new(c, loc), step = block_new(c, loc), end = block_new(c, loc);
    Expr cursor, test;
    jump_value(c, loop, dest.value, loc);
    cursor = merge(c, loop, address, loc);
    store(c, (Expr){byte, cursor.value, 1}, integer(loc, 0), loc);
    next_byte = pointer_add(c, cursor.value, integer(loc, 1), loc);
    test = compute(c, COMPARE, "eq", address, next_byte, limit, loc);
    branch(c, test, end, step, loc);
    block_enter(c, step);
    jump_value(c, loop, next_byte, loc);
    block_enter(c, end);
}

static void initialize_zero(Frontend *c, Expr dest, Location loc)
{
    CKind k = kind(c, dest.type);
    if (k == C_ARRAY || k == C_RECORD) {
        unsigned alignment, size = layout(c, dest.type, &alignment, loc);
        if (size >= 64 || (k == C_RECORD && c->records[c->types[dest.type].ref].is_union)) {
            clear_bytes(c, dest, size, loc);
            return;
        }
    }
    if (k == C_ARRAY) {
        unsigned i;
        for (i = 0; i < c->types[dest.type].extent; ++i)
            initialize_zero(c, array_object(c, dest, i, loc), loc);
    } else if (k == C_RECORD) {
        Record *r = &c->records[c->types[dest.type].ref];
        unsigned i;
        for (i = 0; i < r->count; ++i)
            if (r->members[i].method < 0)
                initialize_zero(c, field_object(c, dest, &r->members[i], loc), loc);
    } else {
        store(c, dest, integer(loc, 0), loc);
    }
}

static int zero_list(Parser *p)
{
    Parser after;
    if (strcmp(p->text, "0"))
        return 0;
    after = *p;
    next(&after);
    take(&after, ",");
    if (!take(&after, "}"))
        return 0;
    *p = after;
    return 1;
}

static unsigned char *array_string(Frontend *c, Parser *p, CType type, unsigned *length)
{
    Parser look = *p;
    int braced = take(&look, "{");
    unsigned char *data;
    unsigned bound = c->types[type].extent;
    if (!character_type(c, array_element(c, type)) || strcmp(look.text, "\""))
        return NULL;
    data = string_bytes(&look, length);
    if (bound && *length - 1 > bound)
        fail(p->loc, "string initializer exceeds array bound", NULL);
    if (braced) {
        take(&look, ",");
        expect(&look, "}");
    }
    *p = look;
    return data;
}

static unsigned initializer_elements(Parser *p, Location loc)
{
    unsigned depth = 0, count = 0;
    int element = 0;
    expect(p, "{");
    while (p->text[0]) {
        if (!depth && take(p, "}")) {
            count += element;
            if (!count)
                fail(loc, "empty initializer cannot determine array size", NULL);
            return count;
        }
        if (!depth && take(p, ",")) {
            if (!element)
                fail(p->loc, "missing array initializer element", NULL);
            count++;
            element = 0;
            continue;
        }
        if (!strcmp(p->text, "{") || !strcmp(p->text, "(") || !strcmp(p->text, "["))
            depth++;
        else if (!strcmp(p->text, "}") || !strcmp(p->text, ")") || !strcmp(p->text, "]")) {
            if (!depth)
                fail(p->loc, "invalid array initializer", NULL);
            depth--;
        }
        element = 1;
        next(p);
    }
    fail(loc, "unterminated array initializer", NULL);
}

static CType complete_array(Frontend *c, CType type, Location loc)
{
    CTypeInfo info = c->types[type];
    Parser look;
    unsigned count;
    unsigned char *data;
    if (info.kind != C_ARRAY || info.extent)
        return type;
    look = *c->p;
    data = array_string(c, &look, type, &count);
    if (data)
        host_resize(data, 0);
    else
        count = initializer_elements(&look, loc);
    return intern_extent(c, C_ARRAY, info.ref, count, info.qualified);
}

static void initialize(Frontend *c, Expr dest, Location loc)
{
    Parser *p = c->p;
    if (kind(c, dest.type) == C_ARRAY) {
        unsigned size;
        unsigned char *data = array_string(c, p, dest.type, &size);
        if (data) {
            unsigned i;
            for (i = 0; i < c->types[dest.type].extent; ++i) {
                Expr element = array_object(c, dest, i, loc);
                store(c, element, integer(loc, i < size ? data[i] : 0), loc);
            }
            host_resize(data, 0);
            return;
        }
    }
    if (!take(p, "{")) {
        if (kind(c, dest.type) == C_ARRAY)
            fail(loc, "array initializer requires braces", NULL);
        copy_object(c, dest, assignment(c), loc);
    } else if (kind(c, dest.type) == C_ARRAY) {
        unsigned i = 0, count = c->types[dest.type].extent;
        if (zero_list(p)) {
            initialize_zero(c, dest, loc);
            return;
        }
        for (;;) {
            if (i == count)
                fail(p->loc, "too many array initializers", NULL);
            initialize(c, array_object(c, dest, i++, loc), loc);
            if (!take(p, ",") || is(c, "}"))
                break;
        }
        expect(p, "}");
        if (i < count) {
            unsigned alignment, bytes = layout(c, array_element(c, dest.type), &alignment, loc);
            if ((count - i) * bytes >= 64)
                clear_bytes(c, array_object(c, dest, i, loc), (count - i) * bytes, loc);
            else
                while (i < count)
                    initialize_zero(c, array_object(c, dest, i++, loc), loc);
        }
    } else if (kind(c, dest.type) != C_RECORD) {
        copy_object(c, dest, assignment(c), loc);
        take(p, ",");
        expect(p, "}");
    } else {
        Record *r = &c->records[c->types[dest.type].ref];
        unsigned i = 0;
        int done = 0;
        if (zero_list(p)) {
            initialize_zero(c, dest, loc);
            return;
        }
        if (r->is_union) {
            initialize(c, field_object(c, dest, &r->members[0], loc), loc);
            take(p, ",");
            expect(p, "}");
            return;
        }
        for (; i < r->count; ++i) {
            Expr field;
            if (r->members[i].method >= 0)
                continue;
            field = field_object(c, dest, &r->members[i], loc);
            if (!done && take(p, "}"))
                done = 1;
            if (done) {
                initialize_zero(c, field, loc);
            } else {
                initialize(c, field, loc);
                if (!take(p, ",")) {
                    expect(p, "}");
                    done = 1;
                }
            }
        }
        if (!done)
            expect(p, "}");
    }
}

static int starts_type(Frontend *c)
{
    return is(c, "typedef") || is(c, "static") || type_token(c, c->p);
}

static Local *local(Frontend *c, const char *name, Expr object, int alias, unsigned scope,
                    Location loc)
{
    unsigned i;
    Local *l;
    for (i = scope; i < c->local_count; ++i) {
        if (!strcmp(c->locals[i].name, name)) {
            if (alias && c->locals[i].alias && c->locals[i].object.type == object.type)
                return &c->locals[i];
            fail(loc, "duplicate local declaration", name);
        }
    }
    if (c->local_count == C_LOCALS)
        fail(loc, "too many C locals", NULL);
    l = &c->locals[c->local_count++];
    strcpy(l->name, name);
    l->object = object;
    l->alias = alias;
    l->global_index = -1;
    return l;
}

static void typedef_names(Frontend *c, CType base, unsigned scope, int file_scope)
{
    do {
        Location loc = c->p->loc;
        char id[NAME_SIZE];
        CType type = declarator(c, base, id, 1);
        if (is(c, "(")) {
            Declarator decl;
            parameter_list(c, &decl, type);
            type = function_type(c, &decl.type);
        }
        Local *entry;
        if (file_scope) {
            char symbol[NAME_SIZE];
            scoped_symbol(symbol, c->unit, id, loc);
            if (ir_global(c->module, symbol) >= 0 || ir_function(c->module, symbol) >= 0)
                fail(loc, "typedef conflicts with an ordinary identifier", id);
        }
        entry = local(c, id, rvalue(type, integer(loc, 0)), 1, scope, loc);
        if (file_scope) {
            CType exposed = type;
            export_name(c, entry);
            while (kind(c, exposed) == C_ARRAY)
                exposed = array_element(c, exposed);
            if (c->exporting && kind(c, exposed) == C_RECORD) {
                Record *r = &c->records[c->types[exposed].ref];
                if (r->complete && r->owner == c->unit)
                    r->public_layout = 1;
            }
        }
    } while (take(c->p, ","));
    expect(c->p, ";");
}

static void global_declaration(Frontend *c, const char *id, CType type, int external, int internal,
                               Location loc);

static void declaration(Frontend *c, unsigned scope)
{
    int alias = take(c->p, "typedef");
    int static_storage = !alias && take(c->p, "static");
    CType base = base_type(c, 0);
    if (alias) {
        typedef_names(c, base, scope, 0);
        return;
    }
    do {
        Location loc = c->p->loc;
        char name_text[NAME_SIZE];
        CType type = declarator(c, base, name_text, 1);
        if (static_storage) {
            unsigned index = c->module->global_count;
            char symbol[NAME_SIZE];
            Local *entry = local(c, name_text, (Expr){type, integer(loc, 0), 1}, 0, scope, loc);
            strcpy(symbol, "ccx.static.");
            decimal(symbol + strlen(symbol), index);
            entry->global_index = (int)index;
            global_declaration(c, symbol, type, 0, 1, loc);
        } else {
            int initialized = take(c->p, "=");
            CType allocation = initialized ? complete_array(c, type, loc) : type;
            Expr dest = object(c, allocation, loc);
            Local *entry = local(c, name_text, dest, 0, scope, loc);
            entry->object.type = type;
            if (initialized)
                initialize(c, dest, loc);
            entry->object.type = allocation;
        }
    } while (take(c->p, ","));
    expect(c->p, ";");
}

static void statement(Frontend *c);

static int label_ahead(const Parser *p)
{
    Parser look = *p;
    if (!identifier(look.text))
        return 0;
    next(&look);
    return take(&look, ":");
}

static Label *label(Frontend *c, Location loc, const char *id)
{
    unsigned i;
    Label *entry;
    for (i = 0; i < c->label_count; ++i)
        if (!strcmp(c->labels[i].name, id))
            return &c->labels[i];
    if (c->label_count == MAX_BLOCKS)
        fail(loc, "too many C labels", id);
    entry = &c->labels[c->label_count++];
    entry->loc = loc;
    entry->block = block_new(c, loc);
    entry->defined = 0;
    strcpy(entry->name, id);
    return entry;
}

static void compound(Frontend *c, unsigned scope)
{
    expect(c->p, "{");
    while (!take(c->p, "}")) {
        if (c->block < 0 && !is(c, "case") && !is(c, "default") && !label_ahead(c->p))
            block_enter(c, block_new(c, c->p->loc));
        if (is(c, "_Static_assert"))
            static_assertion(c);
        else if (starts_type(c))
            declaration(c, scope);
        else
            statement(c);
    }
    c->local_count = scope;
}

static void conditional_loop(Frontend *c, Expr test, unsigned body, Loop *loop, Location loc)
{
    if (!test.lvalue && !test.value.name[0] && test.value.integer) {
        jump(c, body, loc);
    } else {
        if (loop->done < 0)
            loop->done = (int)block_new(c, loc);
        branch(c, test, body, (unsigned)loop->done, loc);
    }
}

static void loop_body(Frontend *c, Loop *loop, unsigned body, Location loc)
{
    Loop *previous = c->loop;
    int *previous_break = c->break_target;
    c->loop = loop;
    c->break_target = &loop->done;
    block_enter(c, body);
    statement(c);
    if (c->block >= 0)
        jump(c, loop->repeat, loc);
    c->loop = previous;
    c->break_target = previous_break;
}

static void finish_loop(Frontend *c, const Loop *loop)
{
    if (loop->done >= 0)
        block_enter(c, (unsigned)loop->done);
}

static void for_statement(Frontend *c, Location loc)
{
    Parser *p = c->p;
    unsigned scope = c->local_count;
    unsigned head, body;
    Loop loop;
    expect(p, "(");
    if (is(c, "static"))
        fail(p->loc, "static storage is invalid in a for initializer", NULL);
    if (starts_type(c)) {
        declaration(c, scope);
    } else if (!take(p, ";")) {
        Expr value = expression(c);
        discard(c, value, loc);
        expect(p, ";");
    }
    head = block_new(c, loc);
    body = block_new(c, loc);
    loop = (Loop){block_new(c, loc), -1};
    jump(c, head, loc);
    block_enter(c, head);
    if (take(p, ";")) {
        jump(c, body, loc);
    } else {
        Expr test = expression(c);
        expect(p, ";");
        conditional_loop(c, test, body, &loop, loc);
    }
    block_enter(c, loop.repeat);
    if (!take(p, ")")) {
        Expr value = expression(c);
        discard(c, value, loc);
        expect(p, ")");
    }
    jump(c, head, loc);
    loop_body(c, &loop, body, loc);
    finish_loop(c, &loop);
    c->local_count = scope;
}

static void switch_label(Frontend *c, Location loc)
{
    Switch *selection = c->selection;
    unsigned block, i;
    if (!selection)
        fail(loc, "case or default label outside a switch", NULL);
    block = block_new(c, loc);
    if (take(c->p, "case")) {
        Expr label = constant_expression(c, 1);
        int64_t value = constant_result(c, selection->type, constant_bits(c, label), loc).value.integer;
        for (i = 0; i < selection->count; ++i)
            if (selection->labels[i].value == value)
                fail(loc, "duplicate case value", NULL);
        selection->labels[selection->count++] = (Case){value, block};
    } else {
        expect(c->p, "default");
        if (selection->fallback >= 0)
            fail(loc, "duplicate default label", NULL);
        selection->fallback = (int)block;
    }
    expect(c->p, ":");
    if (c->block >= 0)
        jump(c, block, loc);
    block_enter(c, block);
    statement(c);
}

static void switch_statement(Frontend *c, Location loc)
{
    Switch selection, *previous = c->selection;
    int *previous_break = c->break_target;
    int done;
    unsigned dispatch, i;
    Expr control;
    Value value;
    expect(c->p, "(");
    control = expression(c);
    expect(c->p, ")");
    if (!integer_type(c, control.type))
        fail(loc, "switch requires an integer expression", NULL);
    selection.type = promoted(c, control.type, scalar(c, C_INT));
    selection.count = 0;
    selection.fallback = -1;
    value = convert(c, control, selection.type, loc);

    dispatch = block_new(c, loc);
    done = (int)block_new(c, loc);
    jump(c, dispatch, loc);

    c->selection = &selection;
    c->break_target = &done;
    if (!is(c, "{") && !is(c, "case") && !is(c, "default"))
        block_enter(c, block_new(c, loc));
    statement(c);
    if (c->block >= 0)
        jump(c, (unsigned)done, loc);
    c->selection = previous;
    c->break_target = previous_break;

    block_enter(c, dispatch);
    for (i = 0; i < selection.count; ++i) {
        const Case *label = &selection.labels[i];
        unsigned next = block_new(c, loc);
        Expr matches = compute(c, COMPARE, "eq", selection.type, value, integer(loc, label->value), loc);
        branch(c, matches, label->block, next, loc);
        block_enter(c, next);
    }
    jump(c, (unsigned)(selection.fallback >= 0 ? selection.fallback : done), loc);
    block_enter(c, (unsigned)done);
}

static void statement(Frontend *c)
{
    Parser *p = c->p;
    Location loc = p->loc;
    if (is(c, "{")) {
        compound(c, c->local_count);
    } else if (take(p, "goto")) {
        char id[NAME_SIZE];
        Label *dest;
        name(p, id);
        expect(p, ";");
        dest = label(c, loc, id);
        jump(c, dest->block, loc);
    } else if (label_ahead(p) && !is(c, "case") && !is(c, "default")) {
        char id[NAME_SIZE];
        Label *dest;
        name(p, id);
        expect(p, ":");
        dest = label(c, loc, id);
        if (dest->defined)
            fail(loc, "duplicate C label", id);
        dest->defined = 1;
        if (c->block >= 0)
            jump(c, dest->block, loc);
        block_enter(c, dest->block);
        statement(c);
    } else if (take(p, "return")) {
        Value v = integer(loc, 0);
        Operation *op;
        if (kind(c, c->proto->result) != C_VOID)
            v = call_argument(c, expression(c), c->proto->result, loc);
        expect(p, ";");
        if (c->block < 0)
            return;
        if (c->fn->no_return)
            fail(loc, "_Noreturn function cannot return", c->fn->name);
        op = append(c, loc, RET);
        op->args[0] = v;
        block_end(c);
    } else if (take(p, "switch")) {
        switch_statement(c, loc);
    } else if (is(c, "case") || is(c, "default")) {
        switch_label(c, loc);
    } else if (take(p, "if")) {
        Expr test;
        unsigned yes, no, join;
        int live;
        expect(p, "(");
        test = expression(c);
        expect(p, ")");
        yes = block_new(c, loc);
        no = block_new(c, loc);
        branch(c, test, yes, no, loc);
        block_enter(c, yes);
        statement(c);
        if (take(p, "else")) {
            live = c->block >= 0;
            join = live ? block_new(c, loc) : 0;
            if (live)
                jump(c, join, loc);
            block_enter(c, no);
            statement(c);
            if (live) {
                if (c->block >= 0)
                    jump(c, join, loc);
                block_enter(c, join);
            }
        } else {
            if (c->block >= 0)
                jump(c, no, loc);
            block_enter(c, no);
        }
    } else if (take(p, "for")) {
        for_statement(c, loc);
    } else if (take(p, "while")) {
        Expr test;
        Loop loop = {block_new(c, loc), -1};
        unsigned body = block_new(c, loc);
        jump(c, loop.repeat, loc);
        block_enter(c, loop.repeat);
        expect(p, "(");
        test = expression(c);
        expect(p, ")");
        conditional_loop(c, test, body, &loop, loc);
        loop_body(c, &loop, body, loc);
        finish_loop(c, &loop);
    } else if (take(p, "do")) {
        Loop loop = {block_new(c, loc), -1};
        unsigned body = block_new(c, loc);
        Expr test;
        jump(c, body, loc);
        loop_body(c, &loop, body, loc);
        block_enter(c, loop.repeat);
        expect(p, "while");
        expect(p, "(");
        test = expression(c);
        expect(p, ")");
        expect(p, ";");
        conditional_loop(c, test, body, &loop, loc);
        finish_loop(c, &loop);
    } else if (take(p, "break")) {
        expect(p, ";");
        if (!c->break_target)
            fail(loc, "break outside a loop or switch", NULL);
        if (*c->break_target < 0)
            *c->break_target = (int)block_new(c, loc);
        jump(c, (unsigned)*c->break_target, loc);
    } else if (take(p, "continue")) {
        expect(p, ";");
        if (!c->loop)
            fail(loc, "continue outside a loop", NULL);
        jump(c, c->loop->repeat, loc);
    } else if (!take(p, ";")) {
        Expr value = expression(c);
        discard(c, value, loc);
        expect(p, ";");
    }
}

static void definition(Frontend *c, unsigned id, const Declarator *decl, Location loc)
{
    unsigned i, scope = c->local_count;
    Function *f = &c->module->functions[id];
    if (!f->declared)
        fail(loc, "duplicate C function definition", f->name);
    c->fn = f;
    c->proto = &c->prototypes[id];
    c->label_count = 0;
    f->declared = 0;
    f->loc = loc;
    block_enter(c, block_new(c, loc));
    for (i = 0; i < decl->type.argc; ++i) {
        CType t = decl->params[i].type;
        Value incoming = named_value(loc, f->def[i].name);
        Expr dest;
        if (!decl->params[i].name[0])
            fail(loc, "parameter name required in definition", f->name);
        if (f->def[i].byval.size) {
            dest = (Expr){t, incoming, 1};
        } else {
            dest = object(c, t, loc);
            store(c, dest, incoming, loc);
        }
        local(c, decl->params[i].name, dest, 0, scope, loc);
    }
    compound(c, scope);
    for (i = 0; i < c->label_count; ++i)
        if (!c->labels[i].defined)
            fail(c->labels[i].loc, "undefined C label", c->labels[i].name);
    if (c->block >= 0) {
        if (!ir_block_reachable(f, (unsigned)c->block)) {
            append(c, loc, UNREACHABLE);
        } else {
            if (f->no_return)
                fail(loc, "control reaches end of _Noreturn function", f->name);
            if (f->result != VOID && strcmp(f->name, "main"))
                fail(loc, "control reaches end of non-void function", f->name);
            append(c, loc, RET)->args[0] = integer(loc, 0);
        }
        block_end(c);
    }
}

static int static_address(Frontend *c, CType type, const Global *object,
                          unsigned char *bytes, Location loc)
{
    Parser *p = c->p;
    const char *symbol;
    CType from;
    int addressed = take(p, "&");
    if (!addressed && is(c, "\"")) {
        unsigned id = string_object(c);
        symbol = c->module->globals[id].name;
        from = pointer(c, array_element(c, c->global_types[id]));
    } else if (identifier(p->text)) {
        Parser look = *p;
        char id[NAME_SIZE], qualified[NAME_SIZE];
        const SourceModule *imported = read_name(c, &look, id);
        const SourceModule *unit = imported ? imported : c->unit;
        const Local *entry = file_name(c, imported, id);
        int global, function;
        object_symbol(c, qualified, unit, id, loc);
        global = entry ? entry->global_index : ir_global(c->module, qualified);
        function_symbol(c, qualified, unit, id, loc);
        function = entry ? -1 : ir_function(c->module, qualified);
        if (global >= 0 && !accessible_symbol(c, imported, id, c->global_exports[global]))
            global = -1;
        if (function >= 0 && !accessible_symbol(c, imported, id, c->function_exports[function]))
            function = -1;
        if (global >= 0 && (addressed || kind(c, c->global_types[global]) == C_ARRAY)) {
            CType source = c->global_types[global];
            symbol = c->module->globals[global].name;
            from = pointer(c, addressed ? source : array_element(c, source));
        } else if (function >= 0) {
            symbol = c->module->functions[function].name;
            from = pointer(c, function_type(c, &c->prototypes[function]));
        } else if (addressed) {
            fail(loc, "static pointer initializer requires a symbol with static storage", p->text);
        } else {
            return 0;
        }
        *p = look;
    } else if (addressed) {
        fail(loc, "expected a symbol in static pointer initializer", NULL);
    } else {
        return 0;
    }
    if (!pointer_assignable(c, type, from, loc))
        fail(loc, "incompatible static pointer initializer", symbol);
    ir_data_relocation(c->module, loc, object->name, (unsigned)(bytes - object->initial), symbol);
    return 1;
}

static void global_init(Frontend *c, CType type, Global *object, unsigned char *bytes, Location loc)
{
    Parser *p = c->p;
    int braced;
    if (kind(c, type) == C_ARRAY) {
        unsigned size;
        unsigned char *data = array_string(c, p, type, &size);
        if (data) {
            unsigned bound = c->types[type].extent;
            memcpy(bytes, data, size <= bound ? size : bound);
            host_resize(data, 0);
            return;
        }
    }
    braced = take(p, "{");
    if (kind(c, type) == C_ARRAY) {
        CType elem = array_element(c, type);
        unsigned alignment, step = layout(c, elem, &alignment, loc);
        unsigned i = 0, count = c->types[type].extent;
        if (!braced)
            fail(loc, "global array initializer requires braces", NULL);
        if (zero_list(p))
            return;
        for (;;) {
            if (i == count)
                fail(p->loc, "too many array initializers", NULL);
            global_init(c, elem, object, bytes + i++ * step, p->loc);
            if (!take(p, ",") || is(c, "}"))
                break;
        }
        expect(p, "}");
    } else if (kind(c, type) == C_RECORD) {
        Record *r = &c->records[c->types[type].ref];
        unsigned i;
        if (!braced)
            fail(loc, "global structure initializer requires braces", r->name);
        if (zero_list(p))
            return;
        for (i = 0; i < r->count; ++i) {
            const Member *m = &r->members[i];
            if (m->method >= 0)
                continue;
            global_init(c, m->type, object, bytes + m->offset, p->loc);
            if (!take(p, ",") || r->is_union)
                break;
            if (is(c, "}"))
                break;
        }
        expect(p, "}");
    } else {
        if (kind(c, type) != C_POINTER || !static_address(c, type, object, bytes, loc)) {
            unsigned align, size = layout(c, type, &align, loc);
            uint64_t value = constant_bits(c, constant_expression(c, 1));
            if (kind(c, type) == C_POINTER && value != 0)
                fail(loc, "static pointer initializer requires a null constant or symbol address", NULL);
            put_le(bytes, kind(c, type) == C_BOOL ? value != 0 : value, size);
        }
        if (braced) {
            take(p, ",");
            expect(p, "}");
        }
    }
}

static int readonly_object(Frontend *c, CType t)
{
    while (kind(c, t) == C_ARRAY)
        t = array_element(c, t);
    return (c->types[t].qualified & QUAL_CONST) != 0;
}

static void global_declaration(Frontend *c, const char *id, CType type, int external, int internal,
                               Location loc)
{
    Module *m = c->module;
    unsigned alignment, size;
    CType declared_type = type;
    int index = ir_global(m, id);
    int initialized = take(c->p, "=");
    Global *g;
    if (initialized)
        type = complete_array(c, type, loc);
    size = layout(c, type, &alignment, loc);
    if (!strcmp(id, "_start"))
        fail(loc, "symbol reserved by executable startup", id);
    if (ir_function(m, id) >= 0)
        fail(loc, "symbol is both a function and a global object", id);
    if (index < 0) {
        if (m->global_count == MAX_GLOBALS)
            fail(loc, "too many global objects", NULL);
        index = (int)m->global_count++;
        g = &m->globals[index];
        strcpy(g->name, id);
        g->loc = loc;
        g->size = size;
        g->alignment = alignment;
        g->declared = 1;
        g->internal = internal;
        g->storage = readonly_object(c, type) ? RODATA : BSS;
        c->global_types[index] = declared_type;
    } else {
        g = &m->globals[index];
        if (c->global_types[index] != type)
            fail(loc, "incompatible C global declaration", id);
        if ((!external || internal) && internal != g->internal)
            fail(loc, "conflicting global object linkage", id);
    }
    if (initialized) {
        if (g->initial)
            fail(loc, "duplicate C global initializer", id);
        if (size > MAX_INITIALIZED_DATA)
            fail(loc, "global initializer exceeds size limit", id);
        g->initial = host_resize(NULL, size);
        memset(g->initial, 0, size);
        global_init(c, type, g, g->initial, loc);
        if (g->storage != RODATA)
            g->storage = DATA;
    }
    if (initialized || !external)
        g->declared = 0;
    c->global_types[index] = type;
}

static void file_object(Frontend *c, const char *id, CType type, int external, int internal,
                        int c_abi, Location loc)
{
    char symbol[NAME_SIZE];
    int previous;
    if (c_abi)
        add_foreign_name(c, id, loc);
    else if (foreign_name(c, c->unit, id))
        fail(loc, "C ABI declaration must spell extern \"C\"", id);
    object_symbol(c, symbol, c->unit, id, loc);
    previous = ir_global(c->module, symbol);
    if (c->unit && c->exporting && previous >= 0)
        c->module->globals[previous].internal = 0;
    if (c->unit && !c_abi)
        internal = !c->exporting && (previous < 0 || !c->global_exports[previous]);
    if (c->unit && (!external || is(c, "=")))
        c->unit->defines_symbols = 1;
    global_declaration(c, symbol, type, external, internal, loc);
    if (c->unit && c->exporting && !c_abi)
        c->global_exports[ir_global(c->module, symbol)] = 1;
}

static void external(Frontend *c)
{
    Declarator decl;
    char id_text[NAME_SIZE], symbol[NAME_SIZE];
    Location loc = c->p->loc;
    int id, declared = 0, internal = 0, alias = 0, no_return = 0, method_record = -1, c_abi = 0;
    CType base, type;
    c->exporting = c->unit && take(c->p, "export");
    if (c->unit && is(c, "#"))
        fail(loc, "module directives belong before the declarations in the import list", NULL);
    if (is(c, "_Static_assert")) {
        if (c->exporting)
            fail(loc, "static assertion cannot be exported", NULL);
        static_assertion(c);
        return;
    }
    while (is(c, "_Noreturn") || is(c, "static") || is(c, "extern") || is(c, "typedef")) {
        if (take(c->p, "_Noreturn"))
            no_return = 1;
        else if (take(c->p, "static"))
            internal++;
        else if (take(c->p, "extern")) {
            declared++;
            if (c->unit && is(c, "\"")) {
                if (c->p->token_size != 3 || c->p->token_start[1] != 'C')
                    fail(c->p->loc, "unsupported module linkage language", NULL);
                next(c->p);
                c_abi = 1;
            }
        } else if (take(c->p, "typedef"))
            alias++;
    }
    if (internal + declared + alias > 1 || (c->exporting && internal))
        fail(loc, "conflicting storage classes", NULL);
    base = base_type(c, 1);
    if (alias) {
        if (no_return)
            fail(loc, "_Noreturn requires a function declaration", NULL);
        typedef_names(c, base, 0, 1);
        return;
    }
    if ((kind(c, base) == C_RECORD || kind(c, base) == C_ENUM) && take(c->p, ";")) {
        if (c->exporting && kind(c, base) == C_RECORD) {
            Record *r = &c->records[c->types[base].ref];
            if (r->owner != c->unit || !r->name[0])
                fail(loc, "expected a named structure owned by the exporting module", r->name);
            r->exported = 1;
        }
        if (no_return)
            fail(loc, "_Noreturn requires a function declaration", NULL);
        return;
    }
    type = declarator(c, base, id_text, 1);
    if (take(c->p, "::")) {
        int index;
        char tag[NAME_SIZE];
        Record *r;
        Member *m;
        scoped_symbol(tag, c->unit, id_text, loc);
        index = tag_id(c, tag);
        method_record = index;
        if (internal || c->exporting || c_abi)
            fail(loc, "member method linkage follows its structure", id_text);
        if (index < 0 || !c->records[index].complete)
            fail(loc, "unknown method structure tag", id_text);
        r = &c->records[index];
        name(c->p, id_text);
        m = member(r, id_text);
        if (!m || m->method < 0)
            fail(loc, "method definition has no matching declaration", id_text);
        strcpy(symbol, c->module->functions[m->method].name);
    } else {
        if (ordinary(c, id_text))
            fail(loc, "declaration conflicts with a typedef name", id_text);
        if (!strncmp(id_text, "__ccx_m_", 8))
            fail(loc, "reserved method symbol prefix", id_text);
        if (!is(c, "(")) {
            if (no_return)
                fail(loc, "_Noreturn requires a function declaration", id_text);
            file_object(c, id_text, type, declared, internal, c_abi, loc);
            while (take(c->p, ",")) {
                type = declarator(c, base, id_text, 1);
                if (ordinary(c, id_text))
                    fail(loc, "declaration conflicts with a typedef name", id_text);
                file_object(c, id_text, type, declared, internal, c_abi, loc);
            }
            expect(c->p, ";");
            return;
        }
        if (c_abi) {
            if (!strcmp(id_text, "main"))
                fail(loc, "module entry must be selected by the build manifest", id_text);
            add_foreign_name(c, id_text, loc);
        } else if (foreign_name(c, c->unit, id_text)) {
            fail(loc, "C ABI declaration must spell extern \"C\"", id_text);
        }
        function_symbol(c, symbol, c->unit, id_text, loc);
        if (c->unit && !c_abi && !c->exporting && strcmp(symbol, "main"))
            internal = 1;
    }
    if (ir_global(c->module, symbol) >= 0)
        fail(loc, "symbol is both a function and a global object", symbol);
    if (method_record >= 0)
        method_parameters(c, &decl, type, (unsigned)method_record, loc);
    else
        parameter_list(c, &decl, type);
    id = ir_function(c->module, symbol);
    if (id >= 0) {
        int previous = c->module->functions[id].internal;
        if (!c->unit && internal && !previous)
            fail(loc, "conflicting function linkage", symbol);
        internal = c->exporting ? 0 : previous;
    }
    id = add_function(c, loc, symbol, &decl.type);
    c->module->functions[id].internal = internal;
    if (c->unit && c->exporting && !c_abi)
        c->function_exports[id] = 1;
    if (no_return) {
        Function *f = &c->module->functions[id];
        unsigned i;
        for (i = 0; i < f->operations; ++i)
            if (f->op[i].kind == RET)
                fail(loc, "_Noreturn function cannot return", f->name);
        f->no_return = 1;
    }
    if (!take(c->p, ";")) {
        if (c->unit)
            c->unit->defines_symbols = 1;
        definition(c, (unsigned)id, &decl, loc);
    }
}

static uint64_t hash_byte(uint64_t hash, unsigned byte)
{
    return (hash ^ byte) * UINT64_C(1099511628211);
}

static uint64_t hash_size(uint64_t hash, unsigned n)
{
    unsigned i;
    for (i = 0; i < 4; ++i)
        hash = hash_byte(hash, (n >> (8 * i)) & 255);
    return hash;
}

static uint64_t hash_string(uint64_t hash, const char *text)
{
    while (*text)
        hash = hash_byte(hash, (unsigned char)*text++);
    return hash_byte(hash, 0);
}

static uint64_t hash_record(Frontend *c, uint64_t hash, const Record *r);

static uint64_t hash_type(Frontend *c, uint64_t hash, CType type)
{
    CTypeInfo t = c->types[type];
    hash = hash_byte(hash, (unsigned)t.kind);
    hash = hash_byte(hash, (unsigned)t.qualified);
    if (t.kind == C_POINTER)
        return hash_type(c, hash, t.ref);
    if (t.kind == C_ARRAY)
        return hash_type(c, hash_size(hash, t.extent), array_element(c, type));
    if (t.kind == C_FUNCTION) {
        const Prototype *sig = &c->function_types[t.ref];
        unsigned i;
        hash = hash_type(c, hash, sig->result);
        hash = hash_byte(hash, sig->argc);
        for (i = 0; i < sig->argc; ++i)
            hash = hash_type(c, hash, sig->args[i]);
    }
    if (t.kind == C_RECORD) {
        const Record *r = &c->records[t.ref];
        if (r->is_union)
            hash = hash_byte(hash, 'u');
        return r->name[0] ? hash_string(hash, r->name) : hash_record(c, hash, r);
    }
    return hash;
}

static uint64_t hash_record(Frontend *c, uint64_t hash, const Record *r)
{
    unsigned i;
    hash = hash_string(hash, r->name);
    hash = hash_size(hash, r->size);
    hash = hash_size(hash, r->alignment);
    for (i = 0; i < r->count; ++i) {
        const Member *m = &r->members[i];
        if (m->method >= 0)
            continue;
        hash = hash_string(hash, m->name);
        hash = hash_size(hash, m->offset);
        hash = hash_type(c, hash, m->type);
        if (kind(c, m->type) == C_RECORD && c->records[c->types[m->type].ref].name[0])
            hash = hash_record(c, hash, &c->records[c->types[m->type].ref]);
    }
    return hash_byte(hash, 0);
}

static uint64_t hash_prototype(Frontend *c, uint64_t hash, const Prototype *decl)
{
    unsigned a;
    hash = hash_type(c, hash, decl->result);
    hash = hash_byte(hash, decl->argc);
    for (a = 0; a < decl->argc; ++a) {
        hash = hash_type(c, hash, decl->args[a]);
        if (kind(c, decl->args[a]) == C_RECORD) {
            const Record *r = &c->records[c->types[decl->args[a]].ref];
            if (r->name[0])
                hash = hash_record(c, hash, r);
        }
    }
    return (hash & (uint64_t)INT64_MAX) | 1;
}

static void function_shapes(Frontend *c)
{
    const uint64_t basis = UINT64_C(14695981039346656037);
    unsigned i, j;
    for (i = 0; i < c->module->count; ++i)
        c->module->functions[i].abi_shape = hash_prototype(c, basis, &c->prototypes[i]);
    for (i = 0; i < c->record_count; ++i) {
        const Record *r = &c->records[i];
        uint64_t layout_hash = hash_record(c, basis, r);
        for (j = 0; j < r->count; ++j) {
            int id = r->members[j].method;
            if (id >= 0)
                c->module->functions[id].abi_shape =
                    hash_prototype(c, layout_hash, &c->prototypes[id]);
        }
    }
}

static Frontend *start_frontend(Module *m, const Target *t)
{
    Frontend *c = host_resize(NULL, sizeof *c);
    memset(c, 0, sizeof *c);
    c->module = m;
    c->target = t;
    strcpy(m->target, t->name);
    m->layout = target_layout(t);
    return c;
}

static void parse_unit(Frontend *c, Parser *p)
{
    c->p = p;
    c->local_count = 0;
    while (p->text[0])
        external(c);
}

void c_parse(Module *m, const Target *t, Parser *p)
{
    Frontend *c = start_frontend(m, t);
    parse_unit(c, p);
    function_shapes(c);
    host_resize(c, 0);
}

static void target_constant(Frontend *c, const char *name, int value)
{
    Local constant = {0};
    strcpy(constant.name, name);
    constant.object = rvalue(scalar(c, C_INT), integer((Location){0}, value));
    constant.global_index = -1;
    export_name(c, &constant);
}

static void add_target_modules(Frontend *c, SourceModule *const *order, unsigned count)
{
    unsigned added = 0, i, j;
    c->exporting = 1;
    for (i = 0; i < count; ++i) {
        for (j = 0; j < order[i]->import_count; ++j) {
            SourceModule *module = order[i]->imports[j].module;
            unsigned flag = 1u << module->kind, k = 0;
            const char *name;
            int value;
            if (module->kind == MODULE_SOURCE || (added & flag))
                continue;
            added |= flag;
            c->unit = module;
            while ((name = target_module_constant(c->target, module->kind, k, &value)) != NULL) {
                target_constant(c, name, value);
                ++k;
            }
        }
    }
    c->unit = NULL;
    c->exporting = 0;
}

void c_parse_modules(Module *m, const Target *t, SourceModule *const *order, unsigned count,
                     const SourceModule *entry)
{
    unsigned i;
    Frontend *c = start_frontend(m, t);
    c->entry = entry;
    add_target_modules(c, order, count);
    for (i = 0; i < count; ++i) {
        Parser body = order[i]->body;
        c->unit = order[i];
        parse_unit(c, &body);
    }
    function_shapes(c);
    host_resize(c->exports, 0);
    host_resize(c->foreign, 0);
    host_resize(c, 0);
}
