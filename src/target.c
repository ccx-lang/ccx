#include "ccx.h"

#include <string.h>

static uint64_t mask(unsigned width)
{
    return width == 64 ? UINT64_MAX : (UINT64_C(1) << width) - 1;
}

static int fits(Constraint c, int64_t value)
{
    int64_t top = INT64_C(1) << (c.width - c.sign);
    return value >= (c.sign ? -top : 0) && value < top &&
           !((uint64_t)value & mask(c.align));
}

const Rule *target_rule(const Target *t, const char *rule)
{
    unsigned i;
    for (i = 0; i < t->rule_count; ++i) {
        if (!strcmp(t->rules[i].name, rule))
            return &t->rules[i];
    }
    return NULL;
}

static unsigned instruction_id(const Target *t, const char *insn)
{
    unsigned i;
    for (i = 0; i < t->instruction_count; ++i) {
        if (!strcmp(t->instructions[i].name, insn))
            return i;
    }
    return t->instruction_count;
}

static void parse_instruction(Target *t, Parser *p)
{
    Location loc = p->loc;
    Instruction *insn;
    uint64_t used = 0;
    uint32_t source[MAX_OPERANDS] = {0};
    unsigned i;
    if (t->instruction_count == MAX_INSNS)
        fail(loc, "too many target instructions", NULL);
    insn = &t->instructions[t->instruction_count];
    name(p, insn->name);
    if (instruction_id(t, insn->name) != t->instruction_count)
        fail(loc, "duplicate target instruction", insn->name);
    insn->word = unsigned_number(p);
    insn->bytes = take(p, "size") ? bounded(p, 8) : 4;
    if (!insn->bytes || (insn->word & ~mask(8 * insn->bytes)))
        fail(loc, "instruction bits exceed its byte size", insn->name);
    if (insn->bytes % t->text_align)
        fail(loc, "instruction size violates target text alignment", insn->name);
    expect(p, "(");
    if (!take(p, ")")) {
        do {
            Constraint *c;
            if (insn->argc == MAX_OPERANDS)
                fail(p->loc, "too many instruction operands", NULL);
            c = &insn->constraints[insn->argc++];
            if (take(p, "s"))
                c->sign = 1;
            else
                expect(p, "u");
            c->width = bounded(p, 32);
            if (!c->width)
                fail(p->loc, "operand width must be positive", NULL);
            c->align = bounded(p, c->width - 1);
        } while (take(p, ","));
        expect(p, ")");
    }
    expect(p, "{");
    while (!take(p, "}")) {
        Field *f;
        uint64_t bits;
        if (insn->fields == MAX_FIELDS)
            fail(p->loc, "too many instruction fields", NULL);
        f = &insn->field[insn->fields++];
        if (!insn->argc)
            fail(p->loc, "operand field in operandless instruction", NULL);
        f->dst = bounded(p, 8 * insn->bytes - 1);
        f->width = bounded(p, 8 * insn->bytes - f->dst);
        f->operand = bounded(p, insn->argc - 1);
        f->src = bounded(p, insn->constraints[f->operand].width - 1);
        if (!f->width || f->width + f->src > insn->constraints[f->operand].width)
            fail(p->loc, "invalid operand field width", NULL);
        bits = mask(f->width) << f->dst;
        if (bits & (insn->word | used))
            fail(p->loc, "instruction fields overlap", insn->name);
        used |= bits;
        source[f->operand] |= (uint32_t)(mask(f->width) << f->src);
        expect(p, ";");
    }
    for (i = 0; i < insn->argc; ++i) {
        Constraint c = insn->constraints[i];
        if ((source[i] | mask(c.align)) != mask(c.width))
            fail(loc, "instruction operand bits are missing", insn->name);
    }
    t->instruction_count++;
}

static void parse_rule_step(const Target *t, Parser *p, Rule *rule)
{
    char insn_name[NAME_SIZE];
    Location loc = p->loc;
    RuleStep *step;
    const Instruction *insn;
    unsigned i;
    if (rule->count == MAX_RULE_STEPS)
        fail(loc, "too many instructions in target rule", rule->name);
    step = &rule->steps[rule->count++];
    name(p, insn_name);
    step->instruction = instruction_id(t, insn_name);
    if (step->instruction == t->instruction_count)
        fail(loc, "unknown target instruction", insn_name);
    insn = &t->instructions[step->instruction];
    expect(p, "(");
    for (i = 0; i < insn->argc; ++i) {
        if (i)
            expect(p, ",");
        if (take(p, "$")) {
            step->dynamic |= 1u << i;
            step->bindings[i] = bounded(p, MAX_OPERANDS - 1);
        } else {
            step->bindings[i] = number(p);
            if (!fits(insn->constraints[i], step->bindings[i]))
                fail(loc, "constant in rule violates operand constraint", rule->name);
        }
    }
    expect(p, ")");
    expect(p, ";");
}

static void parse_rule(Target *t, Parser *p)
{
    Location loc = p->loc;
    Rule *rule;
    if (t->rule_count == MAX_RULES)
        fail(loc, "too many target rules", NULL);
    rule = &t->rules[t->rule_count];
    name(p, rule->name);
    if (target_rule(t, rule->name))
        fail(loc, "duplicate target rule", rule->name);
    if (take(p, "{")) {
        while (!take(p, "}"))
            parse_rule_step(t, p, rule);
        if (!rule->count)
            fail(loc, "target rule must emit an instruction", rule->name);
    } else {
        parse_rule_step(t, p, rule);
    }
    t->rule_count++;
}

static unsigned rule_inputs(const Target *t, const Rule *rule)
{
    unsigned i, j, slots = 0;
    for (i = 0; i < rule->count; ++i) {
        const RuleStep *step = &rule->steps[i];
        for (j = 0; j < t->instructions[step->instruction].argc; ++j)
            if (step->dynamic & (1u << j))
                slots |= 1u << step->bindings[j];
    }
    return slots;
}

static int patched_rule(const char *name)
{
    return !strcmp(name, "call") || !strcmp(name, "jump") || !strcmp(name, "branch.zero") ||
           !strcmp(name, "addr.high") || !strcmp(name, "addr.low");
}

void target_parse(Target *t, Parser *p)
{
    static const struct {
        const char *name;
        unsigned inputs;
    } required[] = {
        {"const", 2}, {"const.more", 2}, {"shift8", 1}, {"adjust", 1}, {"load", 2},
        {"store", 2}, {"stack.addr", 2}, {"stack.addr.dynamic", 1}, {"adjust.dynamic", 1},
        {"stack.store.i8", 2}, {"mem.addr.dynamic", 2},
        {"mem.load.off.i8u", 3}, {"mem.load.off.i64", 3},
        {"mem.load.i32", 2}, {"mem.load.i64", 2},
        {"mem.store.i32", 2}, {"mem.store.i64", 2}, {"trunc.i32", 1}, {"sext.i64", 1},
        {"mem.load.i8s", 2}, {"mem.load.i8u", 2}, {"mem.store.i8", 2},
        {"narrow.i8.high", 1}, {"narrow.i8s.low", 1}, {"narrow.i8u.low", 1},
        {"zext.i64.high", 1}, {"zext.i64.low", 1},
        {"cmp.diff", 2}, {"cmp.eqz", 1}, {"cmp.nz", 1}, {"cmp.lt.s", 2}, {"cmp.lt.u", 2},
        {"return", 0}, {"call", 1}, {"call.indirect", 1}, {"jump", 1},
        {"addr.high", 2}, {"addr.low", 2},
        {"branch.zero", 2}, {"exit", 0}, {"exit.code", 0}, {"trap", 0}
    };
    unsigned i;
    uint64_t regs = 0;
    Location loc = p->loc;
    expect(p, "target");
    name(p, t->name);
    expect(p, "1");
    expect(p, ";");
    expect(p, "endian");
    expect(p, "little");
    expect(p, ";");
    if (take(p, "platform")) {
        name(p, t->os);
        name(p, t->arch);
        name(p, t->abi);
        expect(p, ";");
    }
    expect(p, "elf");
    t->machine = bounded(p, UINT16_MAX);
    t->flags = bounded(p, UINT32_MAX);
    expect(p, ";");
    t->text_align = 4;
    if (take(p, "text.align")) {
        t->text_align = bounded(p, 16);
        if (!t->text_align || (t->text_align & (t->text_align - 1)))
            fail(loc, "text alignment must be a power of two", NULL);
        expect(p, ";");
    }
    expect(p, "reloc.call");
    t->call_reloc = bounded(p, UINT32_MAX);
    if (!t->call_reloc)
        fail(loc, "call relocation type must be nonzero", NULL);
    expect(p, ";");
    expect(p, "reloc.addr");
    t->page_address = take(p, "page");
    t->rip_address = !t->page_address && take(p, "relative");
    t->addr_hi_reloc = bounded(p, UINT32_MAX);
    if (!t->rip_address) {
        t->addr_lo_reloc = bounded(p, UINT32_MAX);
        t->addr_low_bits = bounded(p, 31);
        if (!t->addr_lo_reloc || !t->addr_low_bits || t->addr_hi_reloc == t->addr_lo_reloc ||
            t->addr_lo_reloc == t->call_reloc)
            fail(loc, "invalid paired address relocation description", NULL);
    }
    if (!t->addr_hi_reloc || t->addr_hi_reloc == t->call_reloc)
        fail(loc, "invalid address relocation type", NULL);
    expect(p, ";");
    if (take(p, "reloc.absolute")) {
        t->absolute_reloc = bounded(p, UINT32_MAX);
        if (!t->absolute_reloc || t->absolute_reloc == t->call_reloc ||
            t->absolute_reloc == t->addr_hi_reloc || t->absolute_reloc == t->addr_lo_reloc)
            fail(loc, "invalid absolute address relocation description", NULL);
        expect(p, ";");
    }
    if (take(p, "reloc.pc.end")) {
        t->pc_end = 1;
        expect(p, ";");
    }
    if (take(p, "reloc.fields")) {
        t->call_field = bounded(p, 4);
        t->address_field = bounded(p, 4);
        if (!t->rip_address && t->address_field)
            fail(loc, "paired address relocation starts at its instruction", NULL);
        expect(p, ";");
    }
    expect(p, "stack");
    t->stack = bounded(p, 63);
    t->alignment = bounded(p, 256);
    if (t->alignment < 8 || (t->alignment & (t->alignment - 1)))
        fail(loc, "stack alignment must be a power of two of at least 8", NULL);
    expect(p, ";");
    if (take(p, "stack.return")) {
        t->stack_return = bounded(p, 8);
        if (t->stack_return && t->stack_return != 8)
            fail(loc, "stack return address must be eight bytes", NULL);
        expect(p, ";");
    }
    expect(p, "layout");
    t->int_align = bounded(p, 4);
    t->long_align = bounded(p, 8);
    t->ptr_align = bounded(p, 8);
    if (!t->int_align || (t->int_align & (t->int_align - 1)) ||
        !t->long_align || (t->long_align & (t->long_align - 1)) ||
        !t->ptr_align || (t->ptr_align & (t->ptr_align - 1)))
        fail(loc, "invalid data-layout alignment", NULL);
    expect(p, ";");
    expect(p, "char");
    if (take(p, "signed"))
        t->char_signed = 1;
    else
        expect(p, "unsigned");
    expect(p, ";");
    expect(p, "abi.aggregate");
    t->aggregate_words = bounded(p, 2);
    if (!t->aggregate_words)
        fail(loc, "aggregate word limit must be positive", NULL);
    expect(p, ";");
    if (take(p, "abi.aggregate.full")) {
        t->aggregate_full = 1;
        expect(p, ";");
    }
    if (take(p, "abi.aggregate.stack")) {
        t->aggregate_stack = 1;
        expect(p, ";");
    }
    if (take(p, "abi.return.pointer")) {
        t->return_pointer = 1;
        expect(p, ";");
    }
    if (take(p, "abi.normalize.i32")) {
        t->normalize_i32 = 1;
        expect(p, ";");
    }
    expect(p, "args");
    while (!take(p, ";")) {
        if (t->argc == MAX_REG_ARGS)
            fail(p->loc, "too many argument registers", NULL);
        t->args[t->argc++] = bounded(p, 63);
    }
    expect(p, "result");
    t->result = bounded(p, 63);
    expect(p, ";");
    t->second_result = 64;
    if (take(p, "result.second")) {
        t->second_result = bounded(p, 63);
        expect(p, ";");
    }
    t->indirect_result = 64;
    if (take(p, "result.indirect")) {
        t->indirect_result = bounded(p, 63);
        expect(p, ";");
    }
    expect(p, "link");
    t->link = bounded(p, 63);
    expect(p, ";");
    expect(p, "scratch");
    t->scratch[0] = bounded(p, 63);
    t->scratch[1] = bounded(p, 63);
    t->scratch[2] = bounded(p, 63);
    expect(p, ";");
    if (take(p, "scratch.save.last")) {
        t->save_scratch = 1;
        expect(p, ";");
    }
    if (take(p, "syscall.stack")) {
        t->syscall_stack = 1;
        expect(p, ";");
    }

    regs = UINT64_C(1) << t->stack;
    if (regs & (UINT64_C(1) << t->link))
        fail(loc, "stack and link registers overlap", NULL);
    regs |= UINT64_C(1) << t->link;
    for (i = 0; i < t->argc; ++i) {
        uint64_t bit = UINT64_C(1) << t->args[i];
        if (regs & bit)
            fail(loc, "overlapping argument register", NULL);
        regs |= bit;
    }
    if (t->result == t->link || t->result == t->stack)
        fail(loc, "result register overlaps stack or link register", NULL);
    regs |= UINT64_C(1) << t->result;
    if (t->second_result < 64) {
        if (t->second_result == t->result || t->second_result == t->link ||
            t->second_result == t->stack)
            fail(loc, "second result register overlaps a reserved register", NULL);
        regs |= UINT64_C(1) << t->second_result;
    }
    if (t->indirect_result < 64) {
        uint64_t bit = UINT64_C(1) << t->indirect_result;
        if (regs & bit)
            fail(loc, "indirect result register overlaps a reserved register", NULL);
        regs |= bit;
    }
    for (i = 0; i < 3; ++i) {
        uint64_t bit = UINT64_C(1) << t->scratch[i];
        if (regs & bit)
            fail(loc, "overlapping scratch register", NULL);
        regs |= bit;
    }
    if (take(p, "branch.flags")) {
        t->branch_flags = 1;
        expect(p, ";");
    }
    if (take(p, "memory.unaligned")) {
        t->unaligned_memory = 1;
        expect(p, ";");
    }
    while (take(p, "syscall")) {
        unsigned index = t->syscall_count++;
        if (index == MAX_TARGET_SYSCALLS)
            fail(p->loc, "too many target system calls", t->name);
        name(p, t->syscall_names[index]);
        if (strcmp(t->os, "linux"))
            fail(p->loc, "system call declarations require a Linux platform", t->name);
        for (i = 0; i < index; ++i)
            if (!strcmp(t->syscall_names[i], t->syscall_names[index]))
                fail(p->loc, "duplicate target system call", t->syscall_names[index]);
        t->syscall_numbers[index] = bounded(p, INT32_MAX);
        expect(p, ";");
    }
    while (take(p, "define")) {
        unsigned index = t->define_count;
        if (index == MAX_TARGET_DEFINES)
            fail(loc, "too many target macros", NULL);
        name(p, t->define_names[index]);
        if (t->define_names[index][strspn(t->define_names[index],
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789")])
            fail(loc, "invalid target macro name", t->define_names[index]);
        for (i = 0; i < index; ++i)
            if (!strcmp(t->define_names[i], t->define_names[index]))
                fail(loc, "duplicate target macro", t->define_names[index]);
        strcpy(t->define_values[index], p->text);
        number(p);
        expect(p, ";");
        t->define_count++;
    }
    while (take(p, "insn"))
        parse_instruction(t, p);
    while (take(p, "rule"))
        parse_rule(t, p);
    expect(p, "");
    for (i = 0; i < sizeof required / sizeof required[0]; ++i) {
        const Rule *rule = target_rule(t, required[i].name);
        if (t->rip_address && !strcmp(required[i].name, "addr.low"))
            continue;
        if (!rule)
            fail(loc, "missing backend rule", required[i].name);
        if (rule_inputs(t, rule) != (t->branch_flags && !strcmp(rule->name, "branch.zero")
                                   ? 1u : (1u << required[i].inputs) - 1))
            fail(loc, "rule has unexpected input bindings", rule->name);
        if (rule->count != 1 && patched_rule(rule->name))
            fail(loc, "relocation rule must encode one instruction", rule->name);
    }
    if (t->branch_flags) {
        const Rule *test = target_rule(t, "branch.test");
        if (!test || rule_inputs(t, test) != 1)
            fail(loc, "flag-based branches require a one-input branch.test rule", NULL);
    }
    if (t->call_field + 4 > target_bytes(t, target_rule(t, "call")) ||
        t->address_field + 4 > target_bytes(t, target_rule(t, "addr.high")))
        fail(loc, "relocation field exceeds its instruction size", NULL);
    if (!t->rip_address && (target_bytes(t, target_rule(t, "addr.high")) != 4 ||
                            target_bytes(t, target_rule(t, "addr.low")) != 4))
        fail(loc, "paired address relocation requires two four-byte instructions", NULL);
    for (i = 0; i < t->rule_count; ++i) {
        const Rule *rule = &t->rules[i];
        size_t len = strlen(rule->name);
        if (len >= 4 && (!strcmp(rule->name + len - 4, ".reg") ||
                         !strcmp(rule->name + len - 4, ".imm"))) {
            if (rule_inputs(t, rule) != 7)
                fail(loc, "arithmetic rule needs three input bindings", rule->name);
        }
    }
}

static int64_t operand(const RuleStep *step, const int64_t *args, unsigned index)
{
    if (step->dynamic & (1u << index))
        return args[step->bindings[index]];
    return step->bindings[index];
}

const char *target_module_constant(const Target *target, ModuleKind kind, unsigned index, int *value)
{
    if (kind == MODULE_TARGET_LINUX && index < target->syscall_count) {
        *value = (int)target->syscall_numbers[index];
        return target->syscall_names[index];
    }
    if (kind == MODULE_TARGET_LAYOUT) {
        if (index == 0) {
            *value = 8;
            return "CHAR_BIT";
        }
        if (index == 1) {
            *value = target->char_signed ? -128 : 0;
            return "CHAR_MIN";
        }
        if (index == 2) {
            *value = target->char_signed ? 127 : 255;
            return "CHAR_MAX";
        }
    }
    return NULL;
}

unsigned target_layout(const Target *t)
{
    return (t->char_signed << 24) | (t->int_align << 16) | (t->long_align << 8) | t->ptr_align;
}

static int step_fits(const Target *t, const RuleStep *step, const int64_t *args)
{
    const Instruction *insn = &t->instructions[step->instruction];
    unsigned i;
    for (i = 0; i < insn->argc; ++i)
        if (!fits(insn->constraints[i], operand(step, args, i)))
            return 0;
    return 1;
}

int target_fits(const Target *t, const Rule *rule, const int64_t *args)
{
    unsigned i;
    for (i = 0; i < rule->count; ++i)
        if (!step_fits(t, &rule->steps[i], args))
            return 0;
    return 1;
}

static uint64_t encode_step(const Target *t, const Rule *rule, unsigned index,
                            const int64_t *args, Location loc)
{
    const RuleStep *step = &rule->steps[index];
    const Instruction *insn = &t->instructions[step->instruction];
    uint64_t word = insn->word;
    unsigned i;
    if (!step_fits(t, step, args))
        fail(loc, "operands outside target encoding range", rule->name);
    for (i = 0; i < insn->fields; ++i) {
        Field f = insn->field[i];
        uint64_t bits = (uint64_t)operand(step, args, f.operand) >> f.src;
        word |= (bits & mask(f.width)) << f.dst;
    }
    return word;
}

unsigned target_bytes(const Target *t, const Rule *rule)
{
    unsigned i, bytes = 0;
    for (i = 0; i < rule->count; ++i)
        bytes += t->instructions[rule->steps[i].instruction].bytes;
    return bytes;
}

void target_encode(const Target *t, const Rule *rule, const int64_t *args,
                   Location loc, unsigned char *out)
{
    unsigned i;
    for (i = 0; i < rule->count; ++i) {
        unsigned size = t->instructions[rule->steps[i].instruction].bytes;
        put_le(out, encode_step(t, rule, i, args, loc), size);
        out += size;
    }
}

uint32_t target_word(const Target *t, const Rule *rule, const int64_t *args, Location loc)
{
    if (rule->count != 1 || target_bytes(t, rule) != 4)
        fail(loc, "expected a single four-byte instruction", rule->name);
    return (uint32_t)encode_step(t, rule, 0, args, loc);
}
