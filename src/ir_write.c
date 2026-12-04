#include "ccx.h"

#include <string.h>

typedef struct {
    char *data;
    size_t size, capacity;
} Text;

static void add(Text *t, const char *s)
{
    size_t n = strlen(s);
    if (n > t->capacity - t->size) {
        size_t capacity = t->capacity ? t->capacity * 2 : 256;
        if (capacity < t->size + n)
            capacity = t->size + n;
        t->data = host_resize(t->data, capacity);
        t->capacity = capacity;
    }
    memcpy(t->data + t->size, s, n);
    t->size += n;
}

static void decimal(Text *t, int64_t integer)
{
    char digits[24], *end = digits + sizeof digits;
    uint64_t magnitude = integer < 0 ? UINT64_C(0) - (uint64_t)integer : (uint64_t)integer;
    *--end = 0;
    do {
        *--end = (char)('0' + magnitude % 10);
        magnitude /= 10;
    } while (magnitude);
    if (integer < 0)
        *--end = '-';
    add(t, end);
}

static void value(Text *t, const Value *v)
{
    if (v->name[0]) {
        add(t, "%");
        add(t, v->name);
    } else {
        decimal(t, v->integer);
    }
}

static void args(Text *t, const Value *values, unsigned count)
{
    unsigned i;
    add(t, "(");
    for (i = 0; i < count; ++i) {
        if (i)
            add(t, ", ");
        value(t, &values[i]);
    }
    add(t, ")");
}

static void param_type(Text *t, Type type, Byval byval)
{
    if (!byval.size) {
        add(t, ir_type_name(type));
        return;
    }
    add(t, "byval(");
    decimal(t, byval.size);
    add(t, ", ");
    decimal(t, byval.alignment);
    add(t, ")");
}

static void params(Text *t, const Definition *defs, unsigned count)
{
    unsigned i;
    add(t, "(");
    for (i = 0; i < count; ++i) {
        if (i)
            add(t, ", ");
        add(t, "%");
        add(t, defs[i].name);
        add(t, ": ");
        param_type(t, defs[i].type, defs[i].byval);
    }
    add(t, ")");
}

static void edge(Text *t, const Edge *e)
{
    add(t, e->label);
    if (e->argc)
        args(t, e->args, e->argc);
}

static void operands(Text *t, const Operation *op)
{
    value(t, &op->args[0]);
    add(t, ", ");
    value(t, &op->args[1]);
}

static void call_result(Text *t, const Operation *op)
{
    param_type(t, op->type, op->return_layout);
    if (op->return_layout.size) {
        add(t, " ");
        value(t, &op->destination);
        add(t, ",");
    }
}

static void memory_alignment(Text *t, const Operation *op)
{
    if (op->alignment) {
        add(t, ", align ");
        decimal(t, op->alignment);
    }
}

static void emit_operation(Text *t, const Function *f, const Operation *op)
{
    const char *type = ir_type_name(op->type);
    add(t, "  ");
    if (op->kind == BINARY || op->kind == ALLOC || op->kind == PTRADD || op->kind == PTRDIFF ||
        op->kind == LOAD || op->kind == COMPARE || op->kind == CAST || op->kind == ADDRESS ||
        ((op->kind == CALL || op->kind == ICALL) && op->type != VOID && !op->return_layout.size)) {
        add(t, "%");
        add(t, f->def[op->result].name);
        add(t, " = ");
    }

    switch (op->kind) {
    case BINARY:
        add(t, op->name);
        add(t, " ");
        operands(t, op);
        break;
    case CALL:
        add(t, "call ");
        call_result(t, op);
        add(t, " @");
        add(t, op->name);
        args(t, op->args, op->argc);
        break;
    case ICALL: {
        unsigned i;
        add(t, "icall ");
        call_result(t, op);
        add(t, " ");
        value(t, &op->callee);
        add(t, "(");
        for (i = 0; i < op->argc; ++i) {
            if (i)
                add(t, ", ");
            param_type(t, op->arg_types[i], op->arg_byval[i]);
            add(t, " ");
            value(t, &op->args[i]);
        }
        add(t, ")");
        break;
    }
    case RET:
        add(t, "ret");
        if (f->result != VOID) {
            add(t, " ");
            value(t, &op->args[0]);
        }
        break;
    case UNREACHABLE:
        add(t, "unreachable");
        break;
    case BR:
        add(t, "br ");
        edge(t, &op->edges[0]);
        break;
    case CBR:
        add(t, "cbr ");
        add(t, type);
        add(t, " ");
        value(t, &op->args[0]);
        add(t, ", ");
        edge(t, &op->edges[0]);
        add(t, ", ");
        edge(t, &op->edges[1]);
        break;
    case ALLOC:
        add(t, "alloc ");
        decimal(t, op->size);
        add(t, ", ");
        decimal(t, op->alignment);
        break;
    case PTRADD:
        add(t, "ptradd ");
        operands(t, op);
        break;
    case PTRDIFF:
        add(t, "ptrdiff ");
        operands(t, op);
        break;
    case LOAD:
        add(t, "load ");
        if (op->volatile_access)
            add(t, "volatile ");
        add(t, op->name[0] ? op->name : type);
        add(t, " ");
        value(t, &op->args[0]);
        memory_alignment(t, op);
        break;
    case STORE:
        add(t, "store ");
        if (op->volatile_access)
            add(t, "volatile ");
        add(t, op->name[0] ? op->name : type);
        add(t, " ");
        operands(t, op);
        memory_alignment(t, op);
        break;
    case COMPARE:
        add(t, "cmp ");
        add(t, op->name);
        add(t, " ");
        add(t, type);
        add(t, " ");
        operands(t, op);
        break;
    case CAST:
        add(t, op->name);
        add(t, " ");
        add(t, type);
        add(t, " ");
        value(t, &op->args[0]);
        break;
    case ADDRESS:
        add(t, "addr @");
        add(t, op->name);
        break;
    }
    add(t, "\n");
}

void ir_write(const char *path, const Module *m)
{
    Text t = {0};
    unsigned i, b, o;
    add(&t, "ir 1\ntarget ");
    add(&t, m->target);
    if (m->layout) {
        add(&t, "\nlayout ");
        decimal(&t, m->layout);
    }
    add(&t, "\n");
    for (i = 0; i < m->global_count; ++i) {
        const Global *g = &m->globals[i];
        unsigned n = g->initial ? g->size : 0, index;
        add(&t, g->internal ? "\nlocal " : "\n");
        add(&t, g->declared ? "extern global @" : "global @");
        add(&t, g->name);
        add(&t, " ");
        add(&t, ir_storage_name(g->storage));
        add(&t, " ");
        decimal(&t, g->size);
        add(&t, ", ");
        decimal(&t, g->alignment);
        while (n && !g->initial[n - 1])
            n--;
        if (n) {
            add(&t, " = {");
            for (index = 0; index < n; ++index) {
                if (index)
                    add(&t, ", ");
                decimal(&t, g->initial[index]);
            }
            add(&t, "}");
        }
        add(&t, ";\n");
    }
    for (i = 0; i < m->relocation_count; ++i) {
        const DataRelocation *reloc = &m->relocations[i];
        add(&t, "\nreloc @");
        add(&t, reloc->object);
        add(&t, ", ");
        decimal(&t, reloc->offset);
        add(&t, ", @");
        add(&t, reloc->symbol);
        add(&t, ";\n");
    }
    for (i = 0; i < m->count; ++i) {
        const Function *f = &m->functions[i];
        add(&t, f->internal ? "\nlocal " : "\n");
        add(&t, f->declared ? "extern @" : "func @");
        add(&t, f->name);
        params(&t, f->def, f->argc);
        add(&t, " -> ");
        param_type(&t, f->result, f->return_layout);
        if (f->abi_shape) {
            add(&t, " abi ");
            decimal(&t, (int64_t)f->abi_shape);
        }
        if (f->declared) {
            add(&t, ";\n");
            continue;
        }
        add(&t, " {\n");
        for (b = 0; b < f->blocks; ++b) {
            const Block *block = &f->block[b];
            add(&t, block->name);
            if (block->argc)
                params(&t, f->def + block->param_base, block->argc);
            add(&t, ":\n");
            for (o = block->first; o < block->end; ++o)
                emit_operation(&t, f, &f->op[o]);
        }
        add(&t, "}\n");
    }
    host_write(path, t.data, t.size, 0);
    host_resize(t.data, 0);
}
