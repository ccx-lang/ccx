#include "ccx.h"

#include <string.h>

int ir_function(const Module *m, const char *name)
{
    unsigned i;
    for (i = 0; i < m->count; ++i)
        if (!strcmp(m->functions[i].name, name))
            return (int)i;
    return -1;
}

int ir_block(const Function *f, const char *name)
{
    unsigned i;
    for (i = 0; i < f->blocks; ++i)
        if (!strcmp(f->block[i].name, name))
            return (int)i;
    return -1;
}

int ir_value(const Function *f, const char *name)
{
    unsigned i;
    for (i = 0; i < f->definitions; ++i)
        if (!strcmp(f->def[i].name, name))
            return (int)i;
    return -1;
}

static Type type(Parser *p)
{
    if (take(p, "i32"))
        return I32;
    expect(p, "i64");
    return I64;
}

static unsigned define(Function *f, Location loc, const char *id, Type t, int block, int order)
{
    Definition *def;
    unsigned index = f->definitions;
    if (index == MAX_VALUES)
        fail(loc, "too many SSA definitions", NULL);
    if (ir_value(f, id) >= 0)
        fail(loc, "duplicate SSA definition", id);
    def = &f->def[f->definitions++];
    def->loc = loc;
    strcpy(def->name, id);
    def->type = t;
    def->block = block;
    def->order = order;
    return index;
}

static unsigned params(Parser *p, Function *f, int block)
{
    unsigned count = 0;
    expect(p, "(");
    if (take(p, ")"))
        return 0;
    do {
        char id[NAME_SIZE];
        Location loc = p->loc;
        Type t;
        if (count == MAX_ARGS)
            fail(loc, "too many parameters", NULL);
        expect(p, "%");
        name(p, id);
        expect(p, ":");
        t = type(p);
        define(f, loc, id, t, block, -1);
        count++;
    } while (take(p, ","));
    expect(p, ")");
    return count;
}

static void value(Parser *p, Value *v)
{
    v->loc = p->loc;
    if (take(p, "%"))
        name(p, v->name);
    else
        v->integer = number(p);
}

static unsigned args(Parser *p, Value out[MAX_ARGS])
{
    unsigned count = 0;
    if (take(p, ")"))
        return 0;
    do {
        if (count == MAX_ARGS)
            fail(p->loc, "too many arguments", NULL);
        value(p, &out[count++]);
    } while (take(p, ","));
    expect(p, ")");
    return count;
}

static void edge(Parser *p, Edge *e)
{
    name(p, e->label);
    if (take(p, "("))
        e->argc = args(p, e->args);
}

static Kind operation(Parser *p, Function *f, int block)
{
    Operation *op;
    unsigned index = f->operations;
    if (index == MAX_IR_OPS)
        fail(p->loc, "too many operations in function", f->name);
    if (index == f->op_capacity) {
        f->op_capacity = index ? index * 2 : 8;
        f->op = host_resize(f->op, f->op_capacity * sizeof *f->op);
    }
    op = &f->op[f->operations++];
    memset(op, 0, sizeof *op);
    op->loc = p->loc;
    if (take(p, "ret")) {
        op->kind = RET;
        value(p, &op->args[0]);
    } else if (take(p, "br")) {
        op->kind = BR;
        edge(p, &op->edges[0]);
    } else if (take(p, "cbr")) {
        op->kind = CBR;
        op->type = type(p);
        value(p, &op->args[0]);
        expect(p, ",");
        edge(p, &op->edges[0]);
        expect(p, ",");
        edge(p, &op->edges[1]);
    } else {
        char id[NAME_SIZE];
        expect(p, "%");
        name(p, id);
        expect(p, "=");
        if (take(p, "call")) {
            op->kind = CALL;
            op->type = type(p);
            expect(p, "@");
            name(p, op->name);
            expect(p, "(");
            op->argc = args(p, op->args);
        } else {
            size_t length;
            op->kind = BINARY;
            name(p, op->name);
            length = strlen(op->name);
            if (length < 5 || op->name[length - 4] != '.')
                fail(op->loc, "operation requires a type suffix", op->name);
            if (!strcmp(op->name + length - 3, "i32"))
                op->type = I32;
            else if (!strcmp(op->name + length - 3, "i64"))
                op->type = I64;
            else
                fail(op->loc, "unsupported integer type", op->name);
            value(p, &op->args[0]);
            expect(p, ",");
            value(p, &op->args[1]);
        }
        op->result = define(f, op->loc, id, op->type, block, (int)index);
    }
    return op->kind;
}

static void function(Parser *p, Module *m, int declared)
{
    Function *f;
    if (m->count == MAX_FUNCS)
        fail(p->loc, "too many functions", NULL);
    f = &m->functions[m->count];
    f->loc = p->loc;
    expect(p, "@");
    name(p, f->name);
    if (ir_function(m, f->name) >= 0)
        fail(f->loc, "duplicate function", f->name);
    m->count++;
    f->argc = params(p, f, -1);
    expect(p, "->");
    f->result = type(p);
    f->declared = declared;
    if (declared) {
        expect(p, ";");
        return;
    }
    expect(p, "{");
    do {
        Block *b;
        Kind last;
        if (f->blocks == MAX_BLOCKS)
            fail(p->loc, "too many basic blocks", f->name);
        b = &f->block[f->blocks];
        b->loc = p->loc;
        name(p, b->name);
        if (ir_block(f, b->name) >= 0)
            fail(b->loc, "duplicate basic block", b->name);
        b->param_base = f->definitions;
        if (!strcmp(p->text, "("))
            b->argc = params(p, f, (int)f->blocks);
        if (!f->blocks && b->argc)
            fail(b->loc, "entry block cannot have block parameters", b->name);
        expect(p, ":");
        b->first = f->operations;
        do {
            last = operation(p, f, (int)f->blocks);
        } while (last == BINARY || last == CALL);
        b->end = f->operations;
        f->blocks++;
    } while (!take(p, "}"));
}

static unsigned edges(const Operation *op)
{
    return op->kind == CBR ? 2 : op->kind == BR;
}

static uint64_t bit(unsigned index)
{
    return UINT64_C(1) << index;
}

static void dominance(const Function *f, uint64_t dom[MAX_BLOCKS])
{
    uint64_t pred[MAX_BLOCKS] = {0};
    uint64_t all = UINT64_MAX >> (64 - f->blocks);
    uint64_t reachable = 1, old;
    unsigned b, i, e;
    int changed;
    for (b = 0; b < f->blocks; ++b) {
        const Operation *op = &f->op[f->block[b].end - 1];
        for (e = 0; e < edges(op); ++e) {
            int dest = ir_block(f, op->edges[e].label);
            if (dest < 0)
                fail(op->loc, "unknown branch destination", op->edges[e].label);
            pred[dest] |= bit(b);
        }
        dom[b] = b ? all : 1;
    }
    do {
        old = reachable;
        for (b = 1; b < f->blocks; ++b)
            if (pred[b] & reachable)
                reachable |= bit(b);
    } while (old != reachable);
    for (b = 1; b < f->blocks; ++b)
        if (!(reachable & bit(b)))
            fail(f->block[b].loc, "unreachable block", f->block[b].name);
    do {
        changed = 0;
        for (b = 1; b < f->blocks; ++b) {
            uint64_t result = all;
            for (i = 0; i < f->blocks; ++i)
                if (pred[b] & bit(i))
                    result &= dom[i];
            result |= bit(b);
            if (result != dom[b]) {
                dom[b] = result;
                changed = 1;
            }
        }
    } while (changed);
}

static void check_value(const Function *f, uint64_t dom, unsigned block,
                        unsigned order, const Value *v, Type expected)
{
    int index;
    const Definition *d;
    if (!v->name[0]) {
        if (expected == I32 && (v->integer < INT32_MIN || v->integer > INT32_MAX))
            fail(v->loc, "literal does not fit i32", NULL);
        return;
    }
    index = ir_value(f, v->name);
    if (index < 0)
        fail(v->loc, "undefined SSA value", v->name);
    d = &f->def[index];
    if (d->type != expected)
        fail(v->loc, "SSA value has wrong type", v->name);
    if (d->block >= 0 && (!(dom & bit((unsigned)d->block)) ||
        ((unsigned)d->block == block && d->order >= (int)order)))
        fail(v->loc, "SSA definition does not dominate use", v->name);
}

static void validate(const Module *m, const Function *f)
{
    uint64_t dom[MAX_BLOCKS];
    unsigned b, i, e, a;
    dominance(f, dom);
    for (b = 0; b < f->blocks; ++b) {
        for (i = f->block[b].first; i < f->block[b].end; ++i) {
            const Operation *op = &f->op[i];
            if (op->kind == BINARY) {
                check_value(f, dom[b], b, i, &op->args[0], op->type);
                check_value(f, dom[b], b, i, &op->args[1], op->type);
            } else if (op->kind == CALL) {
                int id = ir_function(m, op->name);
                const Function *callee;
                if (id < 0)
                    fail(op->loc, "undefined function", op->name);
                callee = &m->functions[id];
                if (op->type != callee->result || op->argc != callee->argc)
                    fail(op->loc, "call does not match function signature", op->name);
                for (a = 0; a < op->argc; ++a)
                    check_value(f, dom[b], b, i, &op->args[a], callee->def[a].type);
            } else if (op->kind == RET) {
                check_value(f, dom[b], b, i, &op->args[0], f->result);
            } else if (op->kind == CBR) {
                check_value(f, dom[b], b, i, &op->args[0], op->type);
            }
            for (e = 0; e < edges(op); ++e) {
                const Edge *edge = &op->edges[e];
                const Block *dest = &f->block[ir_block(f, edge->label)];
                if (edge->argc != dest->argc)
                    fail(op->loc, "branch argument count does not match block", edge->label);
                for (a = 0; a < edge->argc; ++a)
                    check_value(f, dom[b], b, i, &edge->args[a], f->def[dest->param_base + a].type);
            }
        }
    }
}

void ir_parse(Module *m, Parser *p)
{
    unsigned i;
    expect(p, "ir");
    expect(p, "1");
    expect(p, "target");
    name(p, m->target);
    do {
        int declared = take(p, "extern");
        if (!declared)
            expect(p, "func");
        function(p, m, declared);
    } while (*p->text);
    for (i = 0; i < m->count; ++i)
        if (!m->functions[i].declared)
            validate(m, &m->functions[i]);
}
