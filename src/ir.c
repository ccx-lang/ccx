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

int ir_global(const Module *m, const char *name)
{
    unsigned i;
    for (i = 0; i < m->global_count; ++i)
        if (!strcmp(m->globals[i].name, name))
            return (int)i;
    return -1;
}

const char *ir_storage_name(Storage storage)
{
    static const char *const names[] = {"data", "rodata", "bss"};
    return names[storage];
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
    if (take(p, "i64"))
        return I64;
    if (take(p, "ptr"))
        return PTR;
    expect(p, "void");
    return VOID;
}

const char *ir_type_name(Type t)
{
    static const char *const names[] = {"i32", "i64", "ptr", "void"};
    return names[t];
}

int valid_byval(Byval b)
{
    return b.size && b.size <= MAX_BYVAL && b.alignment && b.alignment <= 8 &&
           !(b.alignment & (b.alignment - 1)) && !(b.size % b.alignment);
}

static Type parameter_type(Parser *p, Byval *byval)
{
    Location loc = p->loc;
    if (!take(p, "byval"))
        return type(p);
    expect(p, "(");
    byval->size = bounded(p, MAX_BYVAL);
    expect(p, ",");
    byval->alignment = bounded(p, 8);
    expect(p, ")");
    if (!valid_byval(*byval))
        fail(loc, "invalid byval size or alignment", NULL);
    return PTR;
}

void ir_reserve_definitions(Function *f, unsigned count, Location loc)
{
    if (count > MAX_VALUES)
        fail(loc, "too many SSA definitions", NULL);
    if (count > f->def_capacity) {
        unsigned capacity = f->def_capacity ? f->def_capacity * 2 : 8;
        if (capacity < count)
            capacity = count;
        f->def = host_resize(f->def, capacity * sizeof *f->def);
        f->def_capacity = capacity;
    }
}

unsigned ir_define(Function *f, Location loc, const char *id, Type t, int block, int order)
{
    Definition *def;
    unsigned index = f->definitions;
    if (ir_value(f, id) >= 0)
        fail(loc, "duplicate SSA definition", id);
    if (t == VOID)
        fail(loc, "SSA definition cannot have void type", id);
    ir_reserve_definitions(f, index + 1, loc);
    def = &f->def[f->definitions++];
    def->loc = loc;
    strcpy(def->name, id);
    def->type = t;
    def->block = block;
    def->order = order;
    def->byval = (Byval){0};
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
        unsigned index;
        Location loc = p->loc;
        Type t;
        Byval byval = {0};
        if (count == MAX_ARGS)
            fail(loc, "too many parameters", NULL);
        expect(p, "%");
        name(p, id);
        expect(p, ":");
        t = parameter_type(p, &byval);
        if (block >= 0 && byval.size)
            fail(loc, "byval is only permitted on function parameters", NULL);
        index = ir_define(f, loc, id, t, block, -1);
        f->def[index].byval = byval;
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

Block *ir_append_block(Function *f, Location loc)
{
    Block *b;
    unsigned index = f->blocks;
    if (index == MAX_BLOCKS)
        fail(loc, "too many basic blocks", f->name);
    if (index == f->block_capacity) {
        f->block_capacity = index ? index * 2 : 4;
        f->block = host_resize(f->block, f->block_capacity * sizeof *f->block);
    }
    b = &f->block[f->blocks++];
    memset(b, 0, sizeof *b);
    b->loc = loc;
    return b;
}

Operation *ir_append(Function *f, Location loc, Kind kind)
{
    Operation *op;
    unsigned index = f->operations;
    if (index == MAX_IR_OPS)
        fail(loc, "too many operations in function", f->name);
    if (index == f->op_capacity) {
        f->op_capacity = index ? index * 2 : 8;
        f->op = host_resize(f->op, f->op_capacity * sizeof *f->op);
    }
    op = &f->op[f->operations++];
    memset(op, 0, sizeof *op);
    op->loc = loc;
    op->kind = kind;
    return op;
}

static void memory_alignment(Parser *p, Operation *op)
{
    if (!take(p, ","))
        return;
    expect(p, "align");
    op->alignment = bounded(p, 4096);
    if (!op->alignment || (op->alignment & (op->alignment - 1)))
        fail(op->loc, "invalid memory access alignment", NULL);
}

static void operands(Parser *p, Operation *op)
{
    value(p, &op->args[0]);
    expect(p, ",");
    value(p, &op->args[1]);
}

static void parse_call(Parser *p, Operation *op)
{
    op->kind = take(p, "icall") ? ICALL : CALL;
    if (op->kind == CALL)
        expect(p, "call");
    op->type = parameter_type(p, &op->return_layout);
    if (op->return_layout.size) {
        value(p, &op->destination);
        expect(p, ",");
    }
    if (op->kind == CALL) {
        expect(p, "@");
        name(p, op->name);
        expect(p, "(");
        op->argc = args(p, op->args);
    } else {
        value(p, &op->callee);
        expect(p, "(");
        if (!take(p, ")")) {
            do {
                unsigned i = op->argc;
                if (i == MAX_ARGS)
                    fail(p->loc, "too many indirect call arguments", NULL);
                op->arg_types[i] = parameter_type(p, &op->arg_byval[i]);
                value(p, &op->args[i]);
                op->argc++;
            } while (take(p, ","));
            expect(p, ")");
        }
    }
}

static Kind operation(Parser *p, Function *f, int block)
{
    unsigned index = f->operations;
    Operation *op = ir_append(f, p->loc, BINARY);
    if (take(p, "ret")) {
        op->kind = RET;
        if (f->result != VOID)
            value(p, &op->args[0]);
    } else if (take(p, "unreachable")) {
        op->kind = UNREACHABLE;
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
    } else if (take(p, "store")) {
        op->kind = STORE;
        op->volatile_access = take(p, "volatile");
        if (!strcmp(p->text, "i8") || !strcmp(p->text, "i16")) {
            strcpy(op->name, p->text);
            next(p);
            op->type = I32;
        } else {
            op->type = type(p);
        }
        operands(p, op);
        memory_alignment(p, op);
    } else if (!strcmp(p->text, "call") || !strcmp(p->text, "icall")) {
        parse_call(p, op);
        if (op->type != VOID && !op->return_layout.size)
            fail(op->loc, "standalone call requires void or a result destination", op->name);
    } else {
        char id[NAME_SIZE];
        Type result;
        expect(p, "%");
        name(p, id);
        expect(p, "=");
        if (!strcmp(p->text, "call") || !strcmp(p->text, "icall")) {
            parse_call(p, op);
            if (op->return_layout.size)
                fail(op->loc, "aggregate call uses a result destination", op->name);
        } else if (take(p, "addr")) {
            op->kind = ADDRESS;
            op->type = PTR;
            expect(p, "@");
            name(p, op->name);
        } else if (take(p, "alloc")) {
            op->kind = ALLOC;
            op->type = PTR;
            op->size = bounded(p, MAX_STACK_OBJECT);
            expect(p, ",");
            op->alignment = bounded(p, 256);
        } else if (take(p, "ptradd")) {
            op->kind = PTRADD;
            op->type = PTR;
            strcpy(op->name, "add.wrap.i64");
            operands(p, op);
        } else if (take(p, "ptrdiff")) {
            op->kind = PTRDIFF;
            op->type = I64;
            strcpy(op->name, "sub.wrap.i64");
            operands(p, op);
        } else if (take(p, "load")) {
            op->kind = LOAD;
            op->volatile_access = take(p, "volatile");
            if (!strcmp(p->text, "i8s") || !strcmp(p->text, "i8u") ||
                !strcmp(p->text, "i16s") || !strcmp(p->text, "i16u")) {
                strcpy(op->name, p->text);
                next(p);
                op->type = I32;
            } else {
                op->type = type(p);
            }
            value(p, &op->args[0]);
            memory_alignment(p, op);
        } else if (take(p, "cmp")) {
            op->kind = COMPARE;
            name(p, op->name);
            op->type = type(p);
            operands(p, op);
        } else if (!strcmp(p->text, "ptrtoint") || !strcmp(p->text, "inttoptr")) {
            op->kind = CAST;
            strcpy(op->name, p->text);
            next(p);
            op->type = type(p);
            value(p, &op->args[0]);
        } else if (!strcmp(p->text, "sext") || !strcmp(p->text, "zext") ||
                   !strcmp(p->text, "trunc") || !strcmp(p->text, "narrow.i8s") ||
                   !strcmp(p->text, "narrow.i8u") || !strcmp(p->text, "narrow.i16s") ||
                   !strcmp(p->text, "narrow.i16u")) {
            int extending = !strcmp(p->text, "sext") || !strcmp(p->text, "zext");
            strcpy(op->name, p->text);
            next(p);
            op->kind = CAST;
            op->type = type(p);
            if (op->type != (extending ? I64 : I32))
                fail(op->loc, "invalid integer conversion destination", NULL);
            value(p, &op->args[0]);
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
            operands(p, op);
        }
        result = op->kind == COMPARE ? I32 : op->type;
        op->result = ir_define(f, op->loc, id, result, block, (int)index);
    }
    return op->kind;
}

static void function(Parser *p, Module *m, int declared, int internal)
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
    f->result = parameter_type(p, &f->return_layout);
    if (take(p, "abi")) {
        int64_t shape = number(p);
        if (shape <= 0)
            fail(f->loc, "invalid function ABI shape", f->name);
        f->abi_shape = (uint64_t)shape;
    }
    f->declared = declared;
    f->internal = internal;
    if (declared) {
        expect(p, ";");
        return;
    }
    expect(p, "{");
    do {
        unsigned index = f->blocks;
        Block *b;
        Kind last;
        b = ir_append_block(f, p->loc);
        name(p, b->name);
        if (ir_block(f, b->name) != (int)index)
            fail(b->loc, "duplicate basic block", b->name);
        b->param_base = f->definitions;
        if (!strcmp(p->text, "("))
            b->argc = params(p, f, (int)index);
        if (!index && b->argc)
            fail(b->loc, "entry block cannot have block parameters", b->name);
        expect(p, ":");
        b->first = f->operations;
        do {
            last = operation(p, f, (int)index);
        } while (last != RET && last != BR && last != CBR && last != UNREACHABLE);
        b->end = f->operations;
    } while (!take(p, "}"));
}

void ir_free_function(Function *f)
{
    host_resize(f->def, 0);
    host_resize(f->block, 0);
    host_resize(f->op, 0);
    memset(f, 0, sizeof *f);
}

void ir_free_module(Module *m)
{
    unsigned i;
    for (i = 0; i < m->count; ++i)
        ir_free_function(&m->functions[i]);
    for (i = 0; i < m->global_count; ++i)
        host_resize(m->globals[i].initial, 0);
    host_resize(m->relocations, 0);
    memset(m, 0, sizeof *m);
}

void ir_data_relocation(Module *m, Location loc, const char *object, unsigned offset, const char *symbol)
{
    DataRelocation *reloc;
    unsigned index = m->relocation_count;
    if (index == MAX_DATA_RELOCS)
        fail(loc, "too many IR data relocations", NULL);
    if (index == m->relocation_capacity) {
        m->relocation_capacity = index ? index * 2 : 8;
        m->relocations = host_resize(m->relocations, m->relocation_capacity * sizeof *m->relocations);
    }
    reloc = &m->relocations[m->relocation_count++];
    reloc->loc = loc;
    reloc->offset = offset;
    strcpy(reloc->object, object);
    strcpy(reloc->symbol, symbol);
}

static unsigned edges(const Operation *op)
{
    return op->kind == CBR ? 2 : op->kind == BR;
}

enum { SET_WORDS = (MAX_BLOCKS + 63) / 64 };

typedef struct {
    uint64_t word[SET_WORDS];
} BlockSet;

static int set_has(const BlockSet *set, unsigned n)
{
    return (set->word[n / 64] >> (n % 64)) & 1;
}

static void set_add(BlockSet *set, unsigned n)
{
    set->word[n / 64] |= UINT64_C(1) << (n % 64);
}

static void reachable_blocks(const Function *f, BlockSet *result)
{
    int changed;
    memset(result, 0, sizeof *result);
    set_add(result, 0);
    do {
        unsigned b;
        changed = 0;
        for (b = 0; b < f->blocks; ++b) {
            const Block *block = &f->block[b];
            const Operation *op;
            unsigned e;
            if (!set_has(result, b) || block->end <= block->first)
                continue;
            op = &f->op[block->end - 1];
            for (e = 0; e < edges(op); ++e) {
                int dest = ir_block(f, op->edges[e].label);
                if (dest >= 0 && !set_has(result, (unsigned)dest)) {
                    set_add(result, (unsigned)dest);
                    changed = 1;
                }
            }
        }
    } while (changed);
}

int ir_block_reachable(const Function *f, unsigned index)
{
    BlockSet result;
    reachable_blocks(f, &result);
    return set_has(&result, index);
}

static void dominance(const Function *f, BlockSet *dom)
{
    BlockSet *pred = host_resize(NULL, f->blocks * sizeof *pred);
    BlockSet reachable;
    unsigned b, i, e, w;
    int changed;
    memset(pred, 0, f->blocks * sizeof *pred);
    reachable_blocks(f, &reachable);
    memset(&dom[0], 0, sizeof dom[0]);
    set_add(&dom[0], 0);
    for (b = 0; b < f->blocks; ++b) {
        const Operation *op = &f->op[f->block[b].end - 1];
        for (e = 0; e < edges(op); ++e) {
            int dest = ir_block(f, op->edges[e].label);
            if (dest < 0)
                fail(op->loc, "unknown branch destination", op->edges[e].label);
            set_add(&pred[dest], b);
        }
        if (b && set_has(&reachable, b))
            dom[b] = reachable;
        else if (b)
            memset(&dom[b], 255, sizeof dom[b]);
    }
    do {
        changed = 0;
        for (b = 1; b < f->blocks; ++b) {
            BlockSet result = reachable;
            if (!set_has(&reachable, b))
                continue;
            for (i = 0; i < f->blocks; ++i) {
                if (!set_has(&pred[b], i) || !set_has(&reachable, i))
                    continue;
                for (w = 0; w < SET_WORDS; ++w)
                    result.word[w] &= dom[i].word[w];
            }
            set_add(&result, b);
            if (memcmp(&result, &dom[b], sizeof result)) {
                dom[b] = result;
                changed = 1;
            }
        }
    } while (changed);
    host_resize(pred, 0);
}

static void check_value(const Function *f, const BlockSet *dom, unsigned block,
                        unsigned order, const Value *v, Type expected)
{
    int index;
    const Definition *d;
    if (expected == VOID)
        fail(v->loc, "void is not an operand type", NULL);
    if (!v->name[0]) {
        if (expected == I32 && (v->integer < INT32_MIN || v->integer > INT32_MAX))
            fail(v->loc, "literal does not fit i32", NULL);
        if (expected == PTR && v->integer)
            fail(v->loc, "pointer literal must be null", NULL);
        return;
    }
    index = ir_value(f, v->name);
    if (index < 0)
        fail(v->loc, "undefined SSA value", v->name);
    d = &f->def[index];
    if (d->type != expected)
        fail(v->loc, "SSA value has wrong type", v->name);
    if (d->order >= 0 && f->op[d->order].kind == ALLOC)
        return;
    if (d->block >= 0 && (!set_has(dom, (unsigned)d->block) ||
        ((unsigned)d->block == block && d->order >= (int)order)))
        fail(v->loc, "SSA definition does not dominate use", v->name);
}

static void validate(const Module *m, const Function *f)
{
    BlockSet *dom = host_resize(NULL, f->blocks * sizeof *dom);
    unsigned b, i, e, a;
    dominance(f, dom);
    for (b = 0; b < f->blocks; ++b) {
        for (i = f->block[b].first; i < f->block[b].end; ++i) {
            const Operation *op = &f->op[i];
            if (op->kind == BINARY || op->kind == COMPARE) {
                check_value(f, &dom[b], b, i, &op->args[0], op->type);
                check_value(f, &dom[b], b, i, &op->args[1], op->type);
                if (op->kind == COMPARE && strcmp(op->name, "eq") &&
                    strcmp(op->name, "ne") && strcmp(op->name, "lt.u") &&
                    (strcmp(op->name, "lt.s") || op->type == PTR))
                    fail(op->loc, "unsupported comparison", op->name);
            } else if (op->kind == ALLOC) {
                if (!op->size || !op->alignment || (op->alignment & (op->alignment - 1)))
                    fail(op->loc, "invalid stack object size or alignment", NULL);
            } else if (op->kind == ADDRESS) {
                int object = ir_global(m, op->name);
                int function = ir_function(m, op->name);
                if (object < 0 && function < 0)
                    fail(op->loc, "unknown address symbol", op->name);
                if ((object >= 0 && m->globals[object].internal && m->globals[object].declared) ||
                    (function >= 0 && m->functions[function].internal && m->functions[function].declared))
                    fail(op->loc, "undefined internal symbol", op->name);
            } else if (op->kind == PTRADD) {
                check_value(f, &dom[b], b, i, &op->args[0], PTR);
                check_value(f, &dom[b], b, i, &op->args[1], I64);
            } else if (op->kind == PTRDIFF) {
                check_value(f, &dom[b], b, i, &op->args[0], PTR);
                check_value(f, &dom[b], b, i, &op->args[1], PTR);
            } else if (op->kind == LOAD || op->kind == STORE) {
                if (op->type == VOID)
                    fail(op->loc, "memory access requires a value type", NULL);
                check_value(f, &dom[b], b, i, &op->args[0], PTR);
                if (op->kind == STORE)
                    check_value(f, &dom[b], b, i, &op->args[1], op->type);
            } else if (op->kind == CAST) {
                Type input;
                if (!strcmp(op->name, "inttoptr")) {
                    if (op->type != PTR)
                        fail(op->loc, "inttoptr requires a pointer result", NULL);
                    input = I64;
                } else {
                    if (op->type != I32 && op->type != I64)
                        fail(op->loc, "integer conversion requires integer result", NULL);
                    input = !strcmp(op->name, "ptrtoint") ? PTR :
                            !strcmp(op->name, "trunc") ? I64 : I32;
                }
                check_value(f, &dom[b], b, i, &op->args[0], input);
            } else if (op->kind == CALL) {
                int id = ir_function(m, op->name);
                const Function *callee;
                if (id < 0)
                    fail(op->loc, "undefined function", op->name);
                callee = &m->functions[id];
                if (callee->internal && callee->declared)
                    fail(op->loc, "undefined internal symbol", op->name);
                if (op->type != callee->result || op->argc != callee->argc ||
                    op->return_layout.size != callee->return_layout.size ||
                    op->return_layout.alignment != callee->return_layout.alignment)
                    fail(op->loc, "call does not match function signature", op->name);
                if (op->return_layout.size)
                    check_value(f, &dom[b], b, i, &op->destination, PTR);
                for (a = 0; a < op->argc; ++a)
                    check_value(f, &dom[b], b, i, &op->args[a], callee->def[a].type);
            } else if (op->kind == ICALL) {
                check_value(f, &dom[b], b, i, &op->callee, PTR);
                if (op->return_layout.size)
                    check_value(f, &dom[b], b, i, &op->destination, PTR);
                for (a = 0; a < op->argc; ++a)
                    check_value(f, &dom[b], b, i, &op->args[a], op->arg_types[a]);
            } else if (op->kind == RET && f->result != VOID) {
                check_value(f, &dom[b], b, i, &op->args[0], f->result);
            } else if (op->kind == CBR) {
                check_value(f, &dom[b], b, i, &op->args[0], op->type);
            }
            for (e = 0; e < edges(op); ++e) {
                const Edge *edge = &op->edges[e];
                const Block *dest = &f->block[ir_block(f, edge->label)];
                if (edge->argc != dest->argc)
                    fail(op->loc, "branch argument count does not match block", edge->label);
                for (a = 0; a < edge->argc; ++a)
                    check_value(f, &dom[b], b, i, &edge->args[a], f->def[dest->param_base + a].type);
            }
        }
    }
    host_resize(dom, 0);
}

static void parse_global(Module *m, Parser *p, int declared, int internal)
{
    Global *g;
    unsigned i = 0;
    Location loc = p->loc;
    if (m->global_count == MAX_GLOBALS)
        fail(loc, "too many global objects", NULL);
    g = &m->globals[m->global_count];
    g->loc = loc;
    expect(p, "@");
    name(p, g->name);
    if (ir_global(m, g->name) >= 0)
        fail(loc, "duplicate global object", g->name);
    m->global_count++;
    if (take(p, "data"))
        g->storage = DATA;
    else if (take(p, "rodata"))
        g->storage = RODATA;
    else {
        expect(p, "bss");
        g->storage = BSS;
    }
    g->declared = declared;
    g->internal = internal;
    g->size = bounded(p, MAX_GLOBAL_SIZE);
    expect(p, ",");
    g->alignment = bounded(p, 4096);
    if (!g->size || !g->alignment || (g->alignment & (g->alignment - 1)))
        fail(loc, "invalid global object size or alignment", g->name);
    if (take(p, "=")) {
        if (g->declared || g->storage == BSS || g->size > MAX_INITIALIZED_DATA)
            fail(loc, "invalid initializer for global object", g->name);
        g->initial = host_resize(NULL, g->size);
        memset(g->initial, 0, g->size);
        expect(p, "{");
        if (!take(p, "}")) {
            do {
                if (i == g->size)
                    fail(p->loc, "too many initializer bytes", g->name);
                g->initial[i++] = (unsigned char)bounded(p, 255);
            } while (take(p, ","));
            expect(p, "}");
        }
    }
    expect(p, ";");
}

static void parse_data_relocation(Module *m, Parser *p)
{
    Location loc = p->loc;
    char object[NAME_SIZE], symbol[NAME_SIZE];
    unsigned offset;
    expect(p, "@");
    name(p, object);
    expect(p, ",");
    offset = bounded(p, MAX_INITIALIZED_DATA);
    expect(p, ",");
    expect(p, "@");
    name(p, symbol);
    expect(p, ";");
    ir_data_relocation(m, loc, object, offset, symbol);
}

void ir_parse(Module *m, Parser *p)
{
    expect(p, "ir");
    expect(p, "1");
    expect(p, "target");
    name(p, m->target);
    if (take(p, "layout")) {
        m->layout = bounded(p, UINT32_MAX);
        if (!m->layout)
            fail(p->loc, "data-layout ID must be nonzero", NULL);
    }
    while (*p->text) {
        int internal, declared;
        if (take(p, "reloc")) {
            parse_data_relocation(m, p);
            continue;
        }
        internal = take(p, "local");
        declared = take(p, "extern");
        if (take(p, "global")) {
            parse_global(m, p, declared, internal);
        } else {
            if (!declared)
                expect(p, "func");
            function(p, m, declared, internal);
        }
    }
}

static void validate_data_relocations(const Module *m)
{
    unsigned i, j;
    for (i = 0; i < m->relocation_count; ++i) {
        const DataRelocation *reloc = &m->relocations[i];
        int object = ir_global(m, reloc->object);
        int data = ir_global(m, reloc->symbol);
        int function = ir_function(m, reloc->symbol);
        const Global *g;
        if (object < 0)
            fail(reloc->loc, "unknown data relocation destination", reloc->object);
        g = &m->globals[object];
        if (g->declared || g->storage == BSS || reloc->offset > g->size || g->size - reloc->offset < 8)
            fail(reloc->loc, "data relocation exceeds initialized storage", reloc->object);
        if ((data < 0 && function < 0) ||
            (data >= 0 && m->globals[data].internal && m->globals[data].declared) ||
            (function >= 0 && m->functions[function].internal && m->functions[function].declared))
            fail(reloc->loc, "unknown data relocation symbol", reloc->symbol);
        for (j = 0; j < i; ++j) {
            const DataRelocation *other = &m->relocations[j];
            if (!strcmp(other->object, reloc->object) &&
                other->offset < reloc->offset + 8 && reloc->offset < other->offset + 8)
                fail(reloc->loc, "overlapping data relocations", reloc->object);
        }
        if (g->initial) {
            const unsigned char zero[8] = {0};
            if (memcmp(g->initial + reloc->offset, zero, sizeof zero))
                fail(reloc->loc, "data relocation requires zero initial bytes", reloc->object);
        }
    }
}

void ir_validate(const Module *m)
{
    unsigned i;
    validate_data_relocations(m);
    for (i = 0; i < m->global_count; ++i)
        if (ir_function(m, m->globals[i].name) >= 0)
            fail(m->globals[i].loc, "symbol is both a function and a global object", m->globals[i].name);
    for (i = 0; i < m->count; ++i)
        if (!m->functions[i].declared)
            validate(m, &m->functions[i]);
}
