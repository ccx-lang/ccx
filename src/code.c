#include "ccx.h"

#include <string.h>

typedef struct {
    Code *code;
    const Target *target;
    Function *function;
    unsigned reserve;
    unsigned frame;
    unsigned save_link;
    unsigned return_slot;
    unsigned *objects;
    unsigned parameters[MAX_ARGS];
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
    unsigned i;
    if (e->code->size > MAX_CODE - 4 * rule->count)
        fail(loc, "machine code exceeds size limit", NULL);
    for (i = 0; i < rule->count; ++i) {
        uint32_t word = target_step_word(e->target, rule, i, operands, loc);
        put_le(e->code->bytes + e->code->size, word, 4);
        e->code->size += 4;
    }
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

static void forward(Emitter *e, Location loc, unsigned destination, FixKind kind)
{
    Fixup *fix;
    if (e->code->fix_count == MAX_FIXUPS)
        fail(loc, "too many unresolved code references", NULL);
    fix = &e->code->fixups[e->code->fix_count++];
    fix->loc = loc;
    fix->offset = e->code->size;
    fix->target = destination;
    fix->kind = kind;
    if (kind == FIX_BLOCK || kind == FIX_CALL) {
        emit(e, kind == FIX_BLOCK ? "jump" : "call", loc, 0, 0);
    } else {
        unsigned reg = e->target->scratch[0];
        emit(e, "addr.high", loc, reg, 0);
        emit(e, "addr.low", loc, reg, 0);
    }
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

static unsigned align_up(unsigned offset, unsigned alignment)
{
    return (offset + alignment - 1) & ~(alignment - 1);
}

static int encodes(Emitter *e, const char *name, Location loc, int64_t a, int64_t b, int64_t c)
{
    int64_t args[MAX_OPERANDS] = {a, b, c};
    return target_fits(e->target, required(e->target, name, loc), args);
}

static void stack_address(Emitter *e, Location loc, unsigned reg, unsigned offset)
{
    if (encodes(e, "stack.addr", loc, reg, offset, 0)) {
        emit(e, "stack.addr", loc, reg, offset);
    } else {
        literal(e, loc, reg, offset);
        emit(e, "stack.addr.dynamic", loc, reg, 0);
    }
}

static void stack_load(Emitter *e, Location loc, unsigned reg, unsigned offset)
{
    if (encodes(e, "load", loc, reg, offset, 0)) {
        emit(e, "load", loc, reg, offset);
    } else {
        stack_address(e, loc, reg, offset);
        emit(e, "mem.load.i64", loc, reg, reg);
    }
}

static void stack_store(Emitter *e, Location loc, unsigned reg, unsigned offset, int byte)
{
    const char *rule = byte ? "stack.store.i8" : "store";
    if (encodes(e, rule, loc, reg, offset, 0)) {
        emit(e, rule, loc, reg, offset);
    } else {
        unsigned address = e->target->scratch[2];
        if (address == reg)
            fail(loc, "stack address register cannot be spilled", NULL);
        stack_address(e, loc, address, offset);
        emit(e, byte ? "mem.store.i8" : "mem.store.i64", loc, reg, address);
    }
}

static void adjust_stack(Emitter *e, Location loc, int64_t offset)
{
    if (encodes(e, "adjust", loc, offset, 0, 0)) {
        emit(e, "adjust", loc, offset, 0);
    } else {
        unsigned reg = e->target->scratch[2];
        literal(e, loc, reg, offset);
        emit(e, "adjust.dynamic", loc, reg, 0);
    }
}

static void read_value(Emitter *e, const Value *v, unsigned reg)
{
    if (v->name[0])
        stack_load(e, v->loc, reg, slot(e, (unsigned)ir_value(e->function, v->name)));
    else
        literal(e, v->loc, reg, v->integer);
}

static void canonical_i32(Emitter *e, Location loc, unsigned reg, Type type)
{
    if (type == I32 && e->target->normalize_i32)
        emit(e, "trunc.i32", loc, reg, 0);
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
    canonical_i32(e, op->loc, a, op->type);
    stack_store(e, op->loc, a, slot(e, op->result), 0);
}

static unsigned stack_args(const Target *target, unsigned argc)
{
    return argc > target->argc ? (argc - target->argc) * 8 : 0;
}

static int byval_indirect(const Target *t, Byval b)
{
    return b.size > 8 * t->aggregate_words;
}

static unsigned argument_words(const Target *t, Byval b)
{
    return !b.size || byval_indirect(t, b) ? 1 : align_up(b.size, 8) / 8;
}

static unsigned argument_start(const Target *target, unsigned word, unsigned size)
{
    if (target->aggregate_full && word < target->argc && word + size > target->argc)
        return target->argc;
    return word;
}

static unsigned indirect_result_register(const Target *target, Location loc, unsigned *word)
{
    if (target->indirect_result < 64)
        return target->indirect_result;
    if (!target->argc)
        fail(loc, "target lacks an aggregate return pointer register", target->name);
    return target->args[(*word)++];
}

typedef struct {
    Byval byval[MAX_ARGS];
    unsigned copies[MAX_ARGS];
    unsigned space, return_copy;
} CallLayout;

static CallLayout call_layout(Emitter *e, const Operation *op, const Module *m)
{
    CallLayout layout = {0};
    const Function *f = op->kind == CALL ? &m->functions[ir_function(m, op->name)] : NULL;
    unsigned a, words = byval_indirect(e->target, op->return_layout) && e->target->indirect_result == 64;
    for (a = 0; a < op->argc; ++a) {
        unsigned size;
        layout.byval[a] = f ? f->def[a].byval : op->arg_byval[a];
        size = argument_words(e->target, layout.byval[a]);
        words = argument_start(e->target, words, size) + size;
    }
    layout.space = stack_args(e->target, words);
    for (a = 0; a < op->argc; ++a) {
        Byval b = layout.byval[a];
        if (b.size) {
            layout.copies[a] = layout.space;
            layout.space += align_up(b.size, 8);
        }
    }
    if (op->return_layout.size && !byval_indirect(e->target, op->return_layout)) {
        layout.return_copy = layout.space;
        layout.space += align_up(op->return_layout.size, 8);
    }
    return layout;
}

static void copy_argument(Emitter *e, const Value *arg, Byval b, unsigned dest)
{
    Location loc = arg->loc;
    unsigned src = e->target->scratch[0], val = e->target->scratch[1];
    unsigned address = e->target->scratch[2];
    unsigned i;
    read_value(e, arg, src);
    if (!byval_indirect(e->target, b) && b.size % 8) {
        literal(e, loc, val, 0);
        stack_store(e, loc, val, dest + b.size / 8 * 8, 0);
    }
    for (i = 0; i < b.size;) {
        int byte = b.alignment < 8 || b.size - i < 8;
        const char *rule = byte ? "mem.load.off.i8u" : "mem.load.off.i64";
        if (encodes(e, rule, loc, val, src, i)) {
            emit_rule(e, required(e->target, rule, loc), loc, val, src, i);
        } else {
            literal(e, loc, address, i);
            emit(e, "mem.addr.dynamic", loc, address, src);
            emit(e, byte ? "mem.load.i8u" : "mem.load.i64", loc, val, address);
        }
        stack_store(e, loc, val, dest + i, byte);
        i += byte ? 1 : 8;
    }
}

static void copy_memory(Emitter *e, Location loc, Byval object)
{
    unsigned src = e->target->scratch[0], dest = e->target->scratch[1], val = e->target->scratch[2];
    unsigned i = 0;
    while (i < object.size) {
        int byte = object.alignment < 8 || object.size - i < 8;
        unsigned step = byte ? 1 : 8;
        emit(e, byte ? "mem.load.i8u" : "mem.load.i64", loc, val, src);
        emit(e, byte ? "mem.store.i8" : "mem.store.i64", loc, val, dest);
        i += step;
        if (i < object.size) {
            emit(e, "const.more", loc, src, step);
            emit(e, "const.more", loc, dest, step);
        }
    }
}

static unsigned result_register(const Target *t, Location loc, unsigned word)
{
    if (!word)
        return t->result;
    if (t->second_result == 64)
        fail(loc, "target lacks a second aggregate return register", t->name);
    return t->second_result;
}

static void call(Emitter *e, const Operation *op, const Module *module)
{
    const Target *target = e->target;
    CallLayout layout = call_layout(e, op, module);
    int indirect = byval_indirect(target, op->return_layout);
    unsigned a, word = 0;
    if (indirect)
        read_value(e, &op->destination, indirect_result_register(target, op->loc, &word));
    for (a = 0; a < op->argc; ++a) {
        Byval b = layout.byval[a];
        unsigned n = argument_words(target, b), i;
        word = argument_start(target, word, n);
        if (b.size)
            copy_argument(e, &op->args[a], b, layout.copies[a]);
        for (i = 0; i < n; ++i, ++word) {
            unsigned reg = word < target->argc ? target->args[word] : target->scratch[0];
            if (!b.size)
                read_value(e, &op->args[a], reg);
            else if (byval_indirect(target, b))
                stack_address(e, op->loc, reg, layout.copies[a]);
            else
                stack_load(e, op->loc, reg, layout.copies[a] + i * 8);
            if (word >= target->argc)
                stack_store(e, op->loc, reg, (word - target->argc) * 8, 0);
        }
    }
    if (op->kind == ICALL) {
        read_value(e, &op->callee, target->scratch[0]);
        emit(e, "call.indirect", op->loc, target->scratch[0], 0);
    } else {
        forward(e, op->loc, (unsigned)ir_function(module, op->name), FIX_CALL);
    }
    if (op->return_layout.size) {
        if (!indirect) {
            unsigned i;
            for (i = 0; i < argument_words(target, op->return_layout); ++i)
                stack_store(e, op->loc, result_register(target, op->loc, i), layout.return_copy + i * 8, 0);
            stack_address(e, op->loc, target->scratch[0], layout.return_copy);
            read_value(e, &op->destination, target->scratch[1]);
            copy_memory(e, op->loc, op->return_layout);
        }
    } else if (op->type != VOID) {
        canonical_i32(e, op->loc, target->result, op->type);
        stack_store(e, op->loc, target->result, slot(e, op->result), 0);
    }
}

static void return_value(Emitter *e, const Operation *op)
{
    const Target *t = e->target;
    const Function *f = e->function;
    Byval layout = f->return_layout;
    if (!layout.size) {
        if (f->result != VOID)
            read_value(e, &op->args[0], t->result);
    } else if (byval_indirect(t, layout)) {
        read_value(e, &op->args[0], t->scratch[0]);
        stack_load(e, op->loc, t->scratch[1], e->return_slot);
        copy_memory(e, op->loc, layout);
    } else {
        unsigned i;
        copy_argument(e, &op->args[0], layout, e->return_slot);
        for (i = 0; i < argument_words(t, layout); ++i)
            stack_load(e, op->loc, result_register(t, op->loc, i), e->return_slot + i * 8);
    }
}

static void memory(Emitter *e, const Operation *op)
{
    unsigned a = e->target->scratch[0], b = e->target->scratch[1];
    if (op->kind == ALLOC) {
        stack_address(e, op->loc, a, e->objects[op->result]);
    } else {
        read_value(e, &op->args[0], a);
        if (op->kind == STORE) {
            read_value(e, &op->args[1], b);
            emit(e, op->name[0] ? "mem.store.i8" : op->type == I32 ? "mem.store.i32" : "mem.store.i64",
                 op->loc, b, a);
            return;
        }
        if (op->name[0])
            emit(e, op->name[2] == 's' ? "mem.load.i8s" : "mem.load.i8u", op->loc, a, a);
        else
            emit(e, op->type == I32 ? "mem.load.i32" : "mem.load.i64", op->loc, a, a);
    }
    stack_store(e, op->loc, a, slot(e, op->result), 0);
}

static void compare(Emitter *e, const Operation *op)
{
    unsigned a = e->target->scratch[0], b = e->target->scratch[1];
    read_value(e, &op->args[0], a);
    read_value(e, &op->args[1], b);
    if (!strcmp(op->name, "lt.s") || !strcmp(op->name, "lt.u")) {
        emit(e, op->name[3] == 's' ? "cmp.lt.s" : "cmp.lt.u", op->loc, a, b);
    } else {
        emit(e, "cmp.diff", op->loc, a, b);
        emit(e, !strcmp(op->name, "eq") ? "cmp.eqz" : "cmp.nz", op->loc, a, 0);
    }
    stack_store(e, op->loc, a, slot(e, op->result), 0);
}

static void edge(Emitter *e, const Edge *edge, Location loc)
{
    unsigned id = (unsigned)ir_block(e->function, edge->label);
    const Block *block = &e->function->block[id];
    unsigned i, reg = e->target->scratch[0];
    for (i = 0; i < edge->argc; ++i) {
        read_value(e, &edge->args[i], reg);
        stack_store(e, loc, reg, 8 * i, 0);
    }
    for (i = 0; i < edge->argc; ++i) {
        stack_load(e, loc, reg, 8 * i);
        stack_store(e, loc, reg, slot(e, block->param_base + i), 0);
    }
    forward(e, loc, id, FIX_BLOCK);
}

static void incoming_parameters(Emitter *e)
{
    const Target *t = e->target;
    const Function *f = e->function;
    unsigned a, word = 0;
    if (byval_indirect(t, f->return_layout)) {
        unsigned reg = indirect_result_register(t, f->loc, &word);
        stack_store(e, f->loc, reg, e->return_slot, 0);
    }
    for (a = 0; a < f->argc; ++a) {
        Byval b = f->def[a].byval;
        unsigned n = argument_words(t, b), i;
        int direct = b.size && !byval_indirect(t, b);
        word = argument_start(t, word, n);
        for (i = 0; i < n; ++i, ++word) {
            unsigned reg = word < t->argc ? t->args[word] : t->scratch[0];
            if (word >= t->argc)
                stack_load(e, f->loc, reg, e->frame + (word - t->argc) * 8);
            if (!b.size)
                canonical_i32(e, f->loc, reg, f->def[a].type);
            stack_store(e, f->loc, reg, direct ? e->parameters[a] + i * 8 : slot(e, a), 0);
        }
        if (direct) {
            unsigned reg = t->scratch[0];
            stack_address(e, f->loc, reg, e->parameters[a]);
            stack_store(e, f->loc, reg, slot(e, a), 0);
        }
    }
}

static void generate(Emitter *e, const Module *m)
{
    const Target *t = e->target;
    Function *f = e->function;
    size_t offsets[MAX_BLOCKS];
    unsigned i, b, a, first_fix = e->code->fix_count;
    f->offset = e->code->size;
    e->objects = host_resize(NULL, f->definitions * sizeof *e->objects);

    for (i = 0; i < f->operations; ++i) {
        const Operation *op = &f->op[i];
        unsigned size = 0;
        if (op->kind == CALL || op->kind == ICALL) {
            e->save_link = 1;
            size = call_layout(e, op, m).space;
        } else if (op->kind == BR || op->kind == CBR) {
            size = op->edges[0].argc * 8;
            if (op->edges[1].argc * 8 > size)
                size = op->edges[1].argc * 8;
        }
        if (size > e->reserve)
            e->reserve = size;
    }
    e->frame = slot(e, f->definitions) + 8 * e->save_link;
    if (f->return_layout.size) {
        e->return_slot = e->frame;
        e->frame += byval_indirect(t, f->return_layout) ? 8 : align_up(f->return_layout.size, 8);
    }
    for (a = 0; a < f->argc; ++a) {
        Byval b = f->def[a].byval;
        if (!b.size || byval_indirect(t, b))
            continue;
        e->parameters[a] = e->frame;
        e->frame += align_up(b.size, 8);
    }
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
        adjust_stack(e, f->loc, -(int64_t)e->frame);
    if (e->save_link)
        stack_store(e, f->loc, t->link, slot(e, f->definitions), 0);
    incoming_parameters(e);

    for (b = 0; b < f->blocks; ++b) {
        offsets[b] = e->code->size;
        for (i = f->block[b].first; i < f->block[b].end; ++i) {
            const Operation *op = &f->op[i];
            switch (op->kind) {
            case BINARY:
            case PTRADD:
            case PTRDIFF:
                binary(e, op);
                break;
            case CALL:
            case ICALL:
                call(e, op, m);
                break;
            case RET:
                return_value(e, op);
                if (e->save_link)
                    stack_load(e, op->loc, t->link, slot(e, f->definitions));
                if (e->frame)
                    adjust_stack(e, op->loc, e->frame);
                emit(e, "return", op->loc, 0, 0);
                break;
            case UNREACHABLE:
                emit(e, "trap", op->loc, 0, 0);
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
                if (!strcmp(op->name, "zext")) {
                    emit(e, "zext.i64.high", op->loc, reg, 0);
                    emit(e, "zext.i64.low", op->loc, reg, 0);
                } else if (!strncmp(op->name, "narrow.i8", 9)) {
                    emit(e, "narrow.i8.high", op->loc, reg, 0);
                    emit(e, op->name[9] == 's' ? "narrow.i8s.low" : "narrow.i8u.low",
                         op->loc, reg, 0);
                } else if (op->type == I32 || !strcmp(op->name, "sext")) {
                    emit(e, op->type == I32 ? "trunc.i32" : "sext.i64", op->loc, reg, 0);
                }
                stack_store(e, op->loc, reg, slot(e, op->result), 0);
                break;
            }
            case ADDRESS: {
                int id = ir_global(m, op->name);
                if (id >= 0)
                    forward(e, op->loc, (unsigned)id, FIX_OBJECT);
                else
                    forward(e, op->loc, (unsigned)ir_function(m, op->name), FIX_FUNCTION_ADDRESS);
                stack_store(e, op->loc, t->scratch[0], slot(e, op->result), 0);
                break;
            }
            }
        }
    }
    a = first_fix;
    for (i = first_fix; i < e->code->fix_count; ++i) {
        Fixup *fix = &e->code->fixups[i];
        if (fix->kind != FIX_BLOCK)
            e->code->fixups[a++] = *fix;
        else
            patch(e, "jump", fix->loc, fix->offset, offsets[fix->target], 0, 0);
    }
    e->code->fix_count = a;
    f->size = e->code->size - f->offset;
    host_resize(e->objects, 0);
}

void code_reset(Code *code)
{
    unsigned i;
    for (i = 0; i < STORAGE_COUNT; ++i)
        host_resize(code->data[i].bytes, 0);
    memset(code->data, 0, sizeof code->data);
    code->size = 0;
    code->entry_size = 0;
    code->fix_count = 0;
    code->data_fix_count = 0;
}

void code_start(Code *code, const Target *target)
{
    Location loc = {0};
    Emitter e = {0};
    e.code = code;
    e.target = target;
    emit(&e, "call", loc, 0, 0);
    emit(&e, "exit.code", loc, 0, 0);
    emit(&e, "exit", loc, 0, 0);
    code->entry_size = code->size;
}

void code_patch_call(Code *code, const Target *target, Location loc, size_t from, size_t to)
{
    Emitter e = {0};
    e.code = code;
    e.target = target;
    patch(&e, "call", loc, from, to, 0, 0);
}

void code_bind_main(Code *code, const Target *target, const Function *main)
{
    size_t entry = main->offset;
    Location loc = main->loc;
    if (main->result != I32 || (main->argc &&
        (main->argc != 2 || main->def[0].type != I32 || main->def[1].type != PTR ||
         main->def[1].byval.size)))
        fail(loc, "executable entry requires main() or main(i32, ptr) returning i32", NULL);
    if (main->argc) {
        Emitter e = {0};
        if (target->argc < 2)
            fail(loc, "executable entry requires two argument registers", target->name);
        /* Keep the return address set by _start's call to this trampoline. */
        e.code = code;
        e.target = target;
        entry = code->size;
        emit(&e, "entry.argc", loc, target->args[0], target->stack);
        emit(&e, "entry.argv", loc, target->args[1], target->stack);
        emit(&e, "jump", loc, (int64_t)main->offset - (int64_t)code->size, 0);
    }
    code_patch_call(code, target, loc, 0, entry);
}

static void bind_syscall(Code *code, const Target *target, Function *f, Location loc)
{
    Emitter e = {0};
    unsigned arg;
    if (!f->declared || strcmp(f->name, "__ccx_syscall6"))
        return;
    if (f->result != I64 || f->argc != 7)
        fail(loc, "invalid runtime syscall signature", f->name);
    for (arg = 0; arg < f->argc; ++arg)
        if (f->def[arg].type != I64)
            fail(loc, "invalid runtime syscall signature", f->name);
    if (target->argc < f->argc)
        fail(loc, "runtime syscall requires seven argument registers", target->name);
    e.code = code;
    e.target = target;
    f->offset = code->size;
    emit(&e, "syscall.number", loc, target->args[6], 0);
    emit(&e, "syscall.enter", loc, 0, 0);
    emit(&e, "return", loc, 0, 0);
    f->size = code->size - f->offset;
    f->declared = 0;
}

void code_bind_runtime(Code *code, const Target *target, Module *m)
{
    unsigned i;
    for (i = 0; i < code->fix_count; ++i) {
        const Fixup *fix = &code->fixups[i];
        if (fix->kind == FIX_CALL || fix->kind == FIX_FUNCTION_ADDRESS)
            bind_syscall(code, target, &m->functions[fix->target], fix->loc);
    }
    for (i = 0; i < code->data_fix_count; ++i) {
        const DataFixup *fix = &code->data_fixups[i];
        if (fix->function)
            bind_syscall(code, target, &m->functions[fix->target], fix->loc);
    }
}

static void address_words(const Target *target, Location loc, unsigned char out[8],
                          int64_t destination, int64_t place)
{
    int64_t unit = INT64_C(1) << target->addr_low_bits;
    int64_t high, low;
    int64_t operands[MAX_OPERANDS] = {target->scratch[0]};
    if (target->page_address) {
        high = destination / unit - place / unit;
        low = destination % unit;
    } else {
        int64_t distance = destination - place;
        high = distance / unit;
        low = distance % unit;
        if (low >= unit / 2) {
            high++;
            low -= unit;
        } else if (low < -(unit / 2)) {
            high--;
            low += unit;
        }
    }
    operands[1] = high;
    put_le(out, target_word(target, required(target, "addr.high", loc), operands, loc), 4);
    operands[1] = low;
    put_le(out + 4, target_word(target, required(target, "addr.low", loc), operands, loc), 4);
}

void code_check_address(const Target *target, Location loc, const unsigned char *bytes)
{
    unsigned char expected[8];
    address_words(target, loc, expected, 0, 0);
    if (memcmp(expected, bytes, sizeof expected))
        fail(loc, "invalid instructions in address relocation pair", NULL);
}

static size_t symbol_address(const Module *module, Location loc, unsigned target,
                             int function, size_t text, const size_t storage[STORAGE_COUNT])
{
    if (function) {
        const Function *f = &module->functions[target];
        if (f->declared)
            fail(loc, "undefined linked symbol", f->name);
        return text + f->offset;
    } else {
        const Global *g = &module->globals[target];
        if (g->declared)
            fail(loc, "undefined linked symbol", g->name);
        return storage[g->storage] + g->offset;
    }
}

void code_resolve(Code *code, const Target *target, const Module *module,
                  size_t base, size_t text, const size_t storage[STORAGE_COUNT])
{
    unsigned i;
    for (i = 0; i < code->fix_count; ++i) {
        const Fixup *fix = &code->fixups[i];
        size_t destination = symbol_address(module, fix->loc, fix->target, fix->kind != FIX_OBJECT,
                                            text, storage);
        if (fix->kind == FIX_CALL) {
            code_patch_call(code, target, fix->loc, fix->offset, destination - text);
        } else {
            address_words(target, fix->loc, code->bytes + fix->offset, (int64_t)(base + destination),
                          (int64_t)(base + text + fix->offset));
        }
    }
}

void code_add_data_fixup(Code *code, const Target *target, DataFixup fix)
{
    const unsigned char zero[8] = {0};
    Data *data = &code->data[fix.storage];
    unsigned i;
    if (!target->absolute_reloc)
        fail(fix.loc, "target lacks an absolute data relocation", target->name);
    if (fix.storage == BSS || fix.offset > data->size || data->size - fix.offset < sizeof zero)
        fail(fix.loc, "absolute data relocation exceeds section size", NULL);
    if (memcmp(data->bytes + fix.offset, zero, sizeof zero))
        fail(fix.loc, "data relocation requires zero initial bytes", NULL);
    if (code->data_fix_count == MAX_DATA_RELOCS)
        fail(fix.loc, "too many linked data relocations", NULL);
    for (i = 0; i < code->data_fix_count; ++i) {
        const DataFixup *other = &code->data_fixups[i];
        if (other->storage == fix.storage && other->offset < fix.offset + sizeof zero &&
            fix.offset < other->offset + sizeof zero)
            fail(fix.loc, "overlapping absolute data relocations", NULL);
    }
    code->data_fixups[code->data_fix_count++] = fix;
}

void code_resolve_data(Code *code, const Module *module, uint64_t base,
                       size_t text, const size_t storage[STORAGE_COUNT])
{
    unsigned i;
    for (i = 0; i < code->data_fix_count; ++i) {
        const DataFixup *fix = &code->data_fixups[i];
        size_t address = symbol_address(module, fix->loc, fix->target, fix->function,
                                        text, storage);
        put_le(code->data[fix->storage].bytes + fix->offset, base + address, 8);
    }
}

size_t code_data(Code *code, Storage storage, Location loc, const unsigned char *bytes,
                 size_t size, unsigned alignment)
{
    Data *data = &code->data[storage];
    size_t offset = (data->size + alignment - 1) & ~((size_t)alignment - 1);
    size_t limit = storage == BSS ? MAX_GLOBAL_SIZE : MAX_INITIALIZED_DATA;
    if (offset > limit || size > limit - offset)
        fail(loc, "global storage exceeds section size limit", ir_storage_name(storage));
    if (alignment > data->alignment)
        data->alignment = alignment;
    if (storage != BSS && size) {
        if (offset + size > data->capacity) {
            size_t next = data->capacity ? data->capacity * 2 : 256;
            if (next < offset + size)
                next = offset + size;
            data->bytes = host_resize(data->bytes, next);
            data->capacity = next;
        }
        memset(data->bytes + data->size, 0, offset - data->size);
        if (bytes)
            memcpy(data->bytes + offset, bytes, size);
        else
            memset(data->bytes + offset, 0, size);
    }
    data->size = offset + size;
    return offset;
}

void compile(Code *code, Module *m, const Target *target, int executable, int relocatable)
{
    Emitter e = {0};
    unsigned i;
    int main_id = -1;
    e.code = code;
    e.target = target;
    if (!executable && !relocatable && m->global_count)
        fail((Location){0}, "raw code output does not include global storage; use ELF output", NULL);
    if (executable) {
        main_id = ir_function(m, "main");
        if (main_id < 0 || m->functions[main_id].declared || m->functions[main_id].internal)
            fail((Location){0}, "missing main definition", NULL);
        code_start(code, target);
    }
    for (i = 0; i < m->count; ++i) {
        e.function = &m->functions[i];
        if (e.function->declared)
            continue;
        e.reserve = e.frame = e.save_link = 0;
        generate(&e, m);
    }
    if (executable)
        code_bind_main(code, target, &m->functions[main_id]);
    for (i = 0; i < m->global_count; ++i) {
        Global *g = &m->globals[i];
        if (!g->declared)
            g->offset = code_data(code, g->storage, g->loc, g->initial, g->size, g->alignment);
    }
    for (i = 0; i < m->relocation_count; ++i) {
        const DataRelocation *reloc = &m->relocations[i];
        const Global *g = &m->globals[ir_global(m, reloc->object)];
        int id = ir_global(m, reloc->symbol);
        int function = id < 0;
        if (function)
            id = ir_function(m, reloc->symbol);
        code_add_data_fixup(code, target, (DataFixup){reloc->loc, g->offset + reloc->offset,
                            g->storage, (unsigned)id, function});
    }
    if (executable)
        code_bind_runtime(code, target, m);
    if (!executable && !relocatable) {
        const size_t storage[STORAGE_COUNT] = {0};
        code_resolve(code, target, m, 0, 0, storage);
    }
}
