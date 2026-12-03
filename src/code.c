#include "ccx.h"

#include <string.h>

typedef struct {
    Code *code;
    const Target *target;
    Function *function;
    unsigned reserve;
    unsigned frame;
    unsigned save_link;
    unsigned objects[MAX_VALUES];
} Emitter;

void put_le(unsigned char *dst, uint64_t value, unsigned width)
{
    unsigned i;
    for (i = 0; i < width; ++i)
        dst[i] = (unsigned char)(value >> (i * 8));
}

static const Rule *required(const Target *target, const char *name, Location loc)
{
    const Rule *rule = target_rule(target, name);
    if (!rule)
        fail(loc, "target has no lowering rule for operation", name);
    return rule;
}

static void emit_rule(Emitter *e, const Rule *rule, Location loc,
                      int64_t a, int64_t b, int64_t c)
{
    int64_t operands[MAX_OPERANDS] = {a, b, c};
    uint32_t word = target_word(e->target, rule, operands, loc);
    if (e->code->size > MAX_CODE - 4)
        fail(loc, "machine code exceeds size limit", NULL);
    put_le(e->code->bytes + e->code->size, word, 4);
    e->code->size += 4;
}

static void emit(Emitter *e, const char *name, Location loc, int64_t a, int64_t b)
{
    emit_rule(e, required(e->target, name, loc), loc, a, b, 0);
}

static void patch(Emitter *e, const char *rule, Location loc, size_t from, size_t to,
                  int64_t first, int conditional)
{
    int64_t distance = (int64_t)to - (int64_t)from;
    int64_t operands[MAX_OPERANDS] = {distance};
    if (conditional) {
        operands[0] = first;
        operands[1] = distance;
    }
    put_le(e->code->bytes + from,
           target_word(e->target, required(e->target, rule, loc), operands, loc), 4);
}

static void forward(Emitter *e, const char *rule, Location loc, unsigned target, unsigned function)
{
    Fixup *fix;
    if (e->code->fix_count == MAX_FIXUPS)
        fail(loc, "too many unresolved code references", NULL);
    fix = &e->code->fixups[e->code->fix_count++];
    fix->loc = loc;
    fix->offset = e->code->size;
    fix->rule = rule;
    fix->target = target;
    fix->function = function;
    emit(e, rule, loc, 0, 0);
}

static void literal(Emitter *e, Location loc, unsigned reg, int64_t integer)
{
    const Rule *initial = required(e->target, "const", loc);
    int64_t operands[MAX_OPERANDS] = {reg, integer};
    if (target_fits(e->target, initial, operands)) {
        emit_rule(e, initial, loc, reg, integer, 0);
    } else {
        uint64_t bytes = (uint64_t)integer;
        unsigned shift = 56;
        while (shift && !(bytes >> shift))
            shift -= 8;
        emit_rule(e, initial, loc, reg, (int64_t)(bytes >> shift), 0);
        while (shift) {
            unsigned byte;
            shift -= 8;
            byte = (unsigned)((bytes >> shift) & 255);
            emit(e, "shift8", loc, reg, 0);
            if (byte)
                emit(e, "const.more", loc, reg, byte);
        }
    }
}

static unsigned slot(const Emitter *e, unsigned index)
{
    return e->reserve + 8 * index;
}

static void read_value(Emitter *e, const Value *v, unsigned reg)
{
    if (v->name[0])
        emit(e, "load", v->loc, reg, slot(e, (unsigned)ir_value(e->function, v->name)));
    else
        literal(e, v->loc, reg, v->integer);
}

static void binary(Emitter *e, const Operation *op)
{
    char name[NAME_SIZE + 4];
    size_t length = strlen(op->name);
    const Rule *immediate;
    unsigned a = e->target->scratch[0], b = e->target->scratch[1];
    int64_t operands[MAX_OPERANDS] = {a, a, op->args[1].integer};
    memcpy(name, op->name, length);
    strcpy(name + length, ".imm");
    immediate = target_rule(e->target, name);
    read_value(e, &op->args[0], a);
    if (!op->args[1].name[0] && immediate && target_fits(e->target, immediate, operands)) {
        emit_rule(e, immediate, op->loc, a, a, operands[2]);
    } else {
        strcpy(name + length, ".reg");
        read_value(e, &op->args[1], b);
        emit_rule(e, required(e->target, name, op->loc), op->loc, a, a, b);
    }
    emit(e, "store", op->loc, a, slot(e, op->result));
}

static unsigned stack_args(const Target *target, unsigned argc)
{
    return argc > target->argc ? (argc - target->argc) * 8 : 0;
}

static void call(Emitter *e, const Operation *op, const Module *module)
{
    const Target *target = e->target;
    unsigned a;
    for (a = 0; a < op->argc; ++a) {
        if (a < target->argc) {
            read_value(e, &op->args[a], target->args[a]);
        } else {
            read_value(e, &op->args[a], target->scratch[0]);
            emit(e, "store", op->loc, target->scratch[0], (a - target->argc) * 8);
        }
    }
    forward(e, "call", op->loc, (unsigned)ir_function(module, op->name), 1);
    if (op->type != VOID)
        emit(e, "store", op->loc, target->result, slot(e, op->result));
}

static void memory(Emitter *e, const Operation *op)
{
    unsigned a = e->target->scratch[0], b = e->target->scratch[1];
    if (op->kind == ALLOC) {
        emit(e, "stack.addr", op->loc, a, e->objects[op->result]);
    } else {
        read_value(e, &op->args[0], a);
        if (op->kind == STORE) {
            read_value(e, &op->args[1], b);
            emit(e, op->type == I32 ? "mem.store.i32" : "mem.store.i64", op->loc, b, a);
            return;
        }
        emit(e, op->type == I32 ? "mem.load.i32" : "mem.load.i64", op->loc, a, a);
    }
    emit(e, "store", op->loc, a, slot(e, op->result));
}

static void compare(Emitter *e, const Operation *op)
{
    unsigned a = e->target->scratch[0], b = e->target->scratch[1];
    read_value(e, &op->args[0], a);
    read_value(e, &op->args[1], b);
    if (!strcmp(op->name, "lt.s")) {
        emit(e, "cmp.lt.s", op->loc, a, b);
    } else {
        emit(e, "cmp.diff", op->loc, a, b);
        emit(e, !strcmp(op->name, "eq") ? "cmp.eqz" : "cmp.nz", op->loc, a, 0);
    }
    emit(e, "store", op->loc, a, slot(e, op->result));
}

static unsigned align_up(unsigned offset, unsigned alignment)
{
    return (offset + alignment - 1) & ~(alignment - 1);
}

static void edge(Emitter *e, const Edge *edge, Location loc)
{
    unsigned id = (unsigned)ir_block(e->function, edge->label);
    const Block *block = &e->function->block[id];
    unsigned i, reg = e->target->scratch[0];
    for (i = 0; i < edge->argc; ++i) {
        read_value(e, &edge->args[i], reg);
        emit(e, "store", loc, reg, 8 * i);
    }
    for (i = 0; i < edge->argc; ++i) {
        emit(e, "load", loc, reg, 8 * i);
        emit(e, "store", loc, reg, slot(e, block->param_base + i));
    }
    forward(e, "jump", loc, id, 0);
}

static void generate(Emitter *e, const Module *m)
{
    const Target *t = e->target;
    Function *f = e->function;
    size_t offsets[MAX_BLOCKS];
    unsigned i, b, a, first_fix = e->code->fix_count;
    f->offset = e->code->size;

    for (i = 0; i < f->operations; ++i) {
        const Operation *op = &f->op[i];
        unsigned size = 0;
        if (op->kind == CALL) {
            e->save_link = 1;
            size = stack_args(t, op->argc);
        } else if (op->kind == BR || op->kind == CBR) {
            size = op->edges[0].argc * 8;
            if (op->edges[1].argc * 8 > size)
                size = op->edges[1].argc * 8;
        }
        if (size > e->reserve)
            e->reserve = size;
    }
    e->frame = slot(e, f->definitions) + 8 * e->save_link;
    for (i = 0; i < f->operations; ++i) {
        const Operation *op = &f->op[i];
        if (op->kind != ALLOC)
            continue;
        if (op->alignment > t->alignment)
            fail(op->loc, "stack object alignment exceeds target frame alignment", NULL);
        e->frame = align_up(e->frame, op->alignment);
        e->objects[op->result] = e->frame;
        e->frame += op->size;
    }
    e->frame = align_up(e->frame, t->alignment);
    if (e->frame)
        emit(e, "adjust", f->loc, -(int64_t)e->frame, 0);
    if (e->save_link)
        emit(e, "store", f->loc, t->link, slot(e, f->definitions));
    for (a = 0; a < f->argc; ++a) {
        unsigned reg = a < t->argc ? t->args[a] : t->scratch[0];
        if (a >= t->argc)
            emit(e, "load", f->loc, reg, e->frame + (a - t->argc) * 8);
        emit(e, "store", f->loc, reg, slot(e, a));
    }

    for (b = 0; b < f->blocks; ++b) {
        offsets[b] = e->code->size;
        for (i = f->block[b].first; i < f->block[b].end; ++i) {
            const Operation *op = &f->op[i];
            switch (op->kind) {
            case BINARY:
            case PTRADD:
                binary(e, op);
                break;
            case CALL:
                call(e, op, m);
                break;
            case RET:
                if (f->result != VOID)
                    read_value(e, &op->args[0], t->result);
                if (e->save_link)
                    emit(e, "load", op->loc, t->link, slot(e, f->definitions));
                if (e->frame)
                    emit(e, "adjust", op->loc, e->frame, 0);
                emit(e, "return", op->loc, 0, 0);
                break;
            case BR:
                edge(e, &op->edges[0], op->loc);
                break;
            case CBR: {
                size_t skip;
                read_value(e, &op->args[0], t->scratch[0]);
                skip = e->code->size;
                emit(e, "branch.zero", op->loc, t->scratch[0], 0);
                edge(e, &op->edges[0], op->loc);
                patch(e, "branch.zero", op->loc, skip, e->code->size, t->scratch[0], 1);
                edge(e, &op->edges[1], op->loc);
                break;
            }
            case ALLOC:
            case LOAD:
            case STORE:
                memory(e, op);
                break;
            case COMPARE:
                compare(e, op);
                break;
            case CAST: {
                unsigned reg = t->scratch[0];
                read_value(e, &op->args[0], reg);
                emit(e, op->type == I32 ? "trunc.i32" : "sext.i64", op->loc, reg, 0);
                emit(e, "store", op->loc, reg, slot(e, op->result));
                break;
            }
            }
        }
    }
    a = first_fix;
    for (i = first_fix; i < e->code->fix_count; ++i) {
        Fixup *fix = &e->code->fixups[i];
        if (fix->function)
            e->code->fixups[a++] = *fix;
        else
            patch(e, fix->rule, fix->loc, fix->offset, offsets[fix->target], 0, 0);
    }
    e->code->fix_count = a;
    f->size = e->code->size - f->offset;
}

void code_start(Code *code, const Target *target)
{
    Location loc = {0};
    Emitter e = {.code = code, .target = target};
    emit(&e, "call", loc, 0, 0);
    emit(&e, "exit.code", loc, 0, 0);
    emit(&e, "exit", loc, 0, 0);
    code->entry_size = code->size;
}

void code_patch_call(Code *code, const Target *target, Location loc, size_t from, size_t to)
{
    Emitter e = {.code = code, .target = target};
    patch(&e, "call", loc, from, to, 0, 0);
}

void compile(Code *code, Module *m, const Target *target, int executable, int relocatable)
{
    Emitter e = {.code = code, .target = target};
    unsigned i;
    int main_id = -1;
    if (executable) {
        Location loc = {0};
        main_id = ir_function(m, "main");
        if (main_id < 0 || m->functions[main_id].declared ||
            m->functions[main_id].argc || m->functions[main_id].result != I32)
            fail(loc, "executable entry requires main() -> i32", NULL);
        code_start(code, target);
    }
    for (i = 0; i < m->count; ++i) {
        e.function = &m->functions[i];
        if (e.function->declared)
            continue;
        e.reserve = e.frame = e.save_link = 0;
        generate(&e, m);
    }
    if (relocatable)
        return;
    if (executable)
        code_patch_call(code, target, (Location){0}, 0, m->functions[main_id].offset);
    for (i = 0; i < code->fix_count; ++i) {
        const Fixup *fix = &code->fixups[i];
        const Function *callee = &m->functions[fix->target];
        if (callee->declared)
            fail(fix->loc, "unresolved call; emit an object and link its definition", callee->name);
        code_patch_call(code, target, fix->loc, fix->offset, callee->offset);
    }
}
