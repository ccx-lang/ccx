#include "ccx.h"

#include <string.h>

enum {
    ELF_HEADER = 64, PROGRAM_HEADER = 56, SECTION_HEADER = 64, SYMBOL = 24, RELA = 24,
    ARG_TYPE_BYTES = 4, TYPE_BYTES = 2 + MAX_ARGS * ARG_TYPE_BYTES,
    LEGACY_FN_TYPES = TYPE_BYTES + 8, FN_TYPES = LEGACY_FN_TYPES + 4,
    LOAD_ADDRESS = 0x10000, PAGE = 4096, OBJECT_TEXT = 64, EXE_TEXT = 256,
    TEXT = 1, SYMTAB, STRTAB, SHSTRTAB, DATASEC, ROSEC, BSSSEC, RELATEXT, PROFILE, TYPES,
    RELADATA, RELARODATA
};

static size_t align8(size_t offset)
{
    return (offset + 7) & ~(size_t)7;
}

static void section(unsigned char *p, unsigned name, unsigned kind, unsigned flags,
                    uint64_t address, size_t offset, size_t size, unsigned alignment)
{
    put_le(p, name, 4);
    put_le(p + 4, kind, 4);
    put_le(p + 8, flags, 8);
    put_le(p + 16, address, 8);
    put_le(p + 24, offset, 8);
    put_le(p + 32, size, 8);
    put_le(p + 48, alignment, 8);
}

static void symbol(unsigned char *p, size_t name, unsigned binding_and_type,
                   unsigned section, uint64_t value, size_t size)
{
    put_le(p, name, 4);
    p[4] = (unsigned char)binding_and_type;
    put_le(p + 6, section, 2);
    put_le(p + 8, value, 8);
    put_le(p + 16, size, 8);
}

static void signature(unsigned char out[FN_TYPES], const Function *f)
{
    unsigned i;
    memset(out, 0, FN_TYPES);
    out[0] = (unsigned char)f->argc;
    out[1] = (unsigned char)f->result;
    for (i = 0; i < f->argc; ++i) {
        unsigned char *param = out + 2 + i * ARG_TYPE_BYTES;
        param[0] = (unsigned char)f->def[i].type;
        param[1] = (unsigned char)f->def[i].byval.alignment;
        put_le(param + 2, f->def[i].byval.size, 2);
    }
    put_le(out + TYPE_BYTES, f->abi_shape, 8);
    put_le(out + LEGACY_FN_TYPES, f->return_layout.size, 2);
    out[LEGACY_FN_TYPES + 2] = (unsigned char)f->return_layout.alignment;
}

static size_t align_to(size_t offset, unsigned alignment)
{
    return alignment ? (offset + alignment - 1) & ~((size_t)alignment - 1) : offset;
}

static unsigned storage_section(Storage storage)
{
    static const unsigned sections[STORAGE_COUNT] = {DATASEC, ROSEC, BSSSEC};
    return sections[storage];
}

static void global_signature(unsigned char out[FN_TYPES], const Global *g)
{
    memset(out, 0, FN_TYPES);
    put_le(out, g->size, 4);
    put_le(out + 4, g->alignment, 4);
    out[8] = g->storage == RODATA;
}

static void program(unsigned char *p, unsigned type, unsigned flags, size_t offset,
                    size_t file_size, size_t mem_size, unsigned align)
{
    uint64_t address = type == 1 ? LOAD_ADDRESS + offset : 0;
    put_le(p, type, 4);
    put_le(p + 4, flags, 4);
    put_le(p + 8, offset, 8);
    put_le(p + 16, address, 8);
    put_le(p + 24, address, 8);
    put_le(p + 32, file_size, 8);
    put_le(p + 40, mem_size, 8);
    put_le(p + 48, align, 8);
}

static void relocation(unsigned char *r, size_t offset, size_t symbol_id, unsigned type,
                       int64_t addend)
{
    put_le(r, offset, 8);
    put_le(r + 8, ((uint64_t)symbol_id << 32) | type, 8);
    put_le(r + 16, (uint64_t)addend, 8);
}

static int64_t relocation_addend(const Target *target, const Rule *rule, unsigned field)
{
    return target->pc_end ? -(int64_t)(target_bytes(target, rule) - field) : 0;
}

typedef struct {
    size_t functions[MAX_FUNCS], objects[MAX_GLOBALS];
    size_t first_named, first_global, count;
} SymbolPlan;

static void plan_symbols(SymbolPlan *plan, const Module *module, const Code *code,
                         size_t anchors, int executable)
{
    unsigned char functions_used[MAX_FUNCS] = {0}, objects_used[MAX_GLOBALS] = {0};
    size_t i;
    int internal;
    for (i = 0; i < code->fix_count && !executable; ++i) {
        const Fixup *fix = &code->fixups[i];
        if (fix->kind == FIX_OBJECT)
            objects_used[fix->target] = 1;
        else
            functions_used[fix->target] = 1;
    }
    for (i = 0; i < code->data_fix_count && !executable; ++i) {
        const DataFixup *fix = &code->data_fixups[i];
        if (fix->function)
            functions_used[fix->target] = 1;
        else
            objects_used[fix->target] = 1;
    }
    plan->first_named = 2 + anchors;
    plan->count = plan->first_named;
    for (internal = 1; internal >= 0; --internal) {
        if (!internal) {
            plan->first_global = plan->count;
            if (executable)
                plan->count++;
        }
        for (i = 0; i < module->count; ++i) {
            const Function *f = &module->functions[i];
            if (f->internal == internal && (!f->declared || functions_used[i]))
                plan->functions[i] = plan->count++;
        }
        for (i = 0; i < module->global_count; ++i) {
            const Global *g = &module->globals[i];
            if (g->internal == internal && (!g->declared || objects_used[i]))
                plan->objects[i] = plan->count++;
        }
    }
}

unsigned char *elf_image(const Target *target, const Module *module, Code *code,
                         int executable, size_t *image_length)
{
    static const char *const names[] = {
        "", ".text", ".symtab", ".strtab", ".shstrtab", ".data", ".rodata", ".bss",
        ".rela.text", ".ccx.target", ".ccx.types", ".rela.data", ".rela.rodata"
    };
    const char start_name[] = "_start", anchor_name[] = ".Lccx_addr";
    SymbolPlan plan = {0};
    unsigned name_offsets[RELARODATA + 1];
    unsigned sections = executable ? RELATEXT : code->data_fix_count ? RELARODATA + 1 : TYPES + 1;
    size_t section_names_size = 0, target_name_size = strlen(target->name) + 1;
    size_t data_offset[STORAGE_COUNT], i, sym_size, next_name = 1, str_size = 1;
    size_t text = executable ? EXE_TEXT : OBJECT_TEXT;
    uint64_t base = executable ? LOAD_ADDRESS : 0;
    uint64_t text_addr = executable ? base + text : 0;
    size_t end_rx, end_file, end_rw, symtab, strtab, shstrtab, rela, profile, types, shoff, image_size;
    size_t pairs = 0, anchors = 0;
    size_t rela_size, profile_size = executable ? 0 : target_name_size + 4;
    size_t data_rela[STORAGE_COUNT], data_rela_size[STORAGE_COUNT] = {0};
    size_t type_size, type_stride = LEGACY_FN_TYPES;
    int writable = code->data[DATA].size || code->data[BSS].size;
    unsigned char *image, *table;

    for (i = 0; i < sections; ++i) {
        name_offsets[i] = (unsigned)section_names_size;
        section_names_size += strlen(names[i]) + 1;
    }
    data_offset[RODATA] = align_to(text + code->size, code->data[RODATA].alignment);
    end_rx = data_offset[RODATA] + code->data[RODATA].size;
    data_offset[DATA] = align_to(end_rx, executable && writable ? PAGE : code->data[DATA].alignment);
    end_file = data_offset[DATA] + code->data[DATA].size;
    data_offset[BSS] = align_to(end_file, code->data[BSS].alignment);
    end_rw = data_offset[BSS] + code->data[BSS].size;
    symtab = align8(end_file);
    if (executable) {
        code_resolve(code, target, module, (size_t)base, text, data_offset);
        code_resolve_data(code, module, base, text, data_offset);
        str_size += sizeof start_name;
    } else {
        for (i = 0; i < code->fix_count; ++i)
            if (code->fixups[i].kind != FIX_CALL && !target->rip_address)
                pairs++;
        anchors = target->page_address ? 0 : pairs;
        if (anchors)
            str_size += sizeof anchor_name;
        for (i = 0; i < code->data_fix_count; ++i)
            data_rela_size[code->data_fixups[i].storage] += RELA;
    }
    plan_symbols(&plan, module, code, anchors, executable);
    sym_size = plan.count * SYMBOL;
    for (i = 0; i < module->count; ++i)
        if (plan.functions[i] && module->functions[i].return_layout.size)
            type_stride = FN_TYPES;
    type_size = executable ? 0 : (plan.count - plan.first_named) * type_stride;
    for (i = 0; i < module->count; ++i) {
        const Function *f = &module->functions[i];
        if (plan.functions[i]) {
            str_size += strlen(f->name) + 1;
        }
    }
    for (i = 0; i < module->global_count; ++i) {
        const Global *g = &module->globals[i];
        if (plan.objects[i]) {
            str_size += strlen(g->name) + 1;
        }
    }
    rela_size = executable ? 0 : (code->fix_count + pairs) * RELA;
    strtab = symtab + sym_size;
    shstrtab = strtab + str_size;
    rela = align8(shstrtab + section_names_size);
    profile = rela + rela_size;
    types = align8(profile + profile_size);
    data_rela[DATA] = align8(types + type_size);
    data_rela[RODATA] = data_rela[DATA] + data_rela_size[DATA];
    shoff = data_rela[RODATA] + data_rela_size[RODATA];
    image_size = shoff + sections * SECTION_HEADER;
    image = host_resize(NULL, image_size);
    memset(image, 0, image_size);

    memcpy(image, "\177ELF\2\1\1", 7);
    put_le(image + 16, executable ? 2 : 1, 2);
    put_le(image + 18, target->machine, 2);
    put_le(image + 20, 1, 4);
    put_le(image + 24, text_addr, 8);
    put_le(image + 40, shoff, 8);
    put_le(image + 48, target->flags, 4);
    put_le(image + 52, ELF_HEADER, 2);
    put_le(image + 58, SECTION_HEADER, 2);
    put_le(image + 60, sections, 2);
    put_le(image + 62, SHSTRTAB, 2);
    if (executable) {
        unsigned char *phdr = image + ELF_HEADER;
        put_le(image + 32, ELF_HEADER, 8);
        put_le(image + 54, PROGRAM_HEADER, 2);
        put_le(image + 56, writable ? 3 : 2, 2);
        program(phdr, 1, 5, 0, end_rx, end_rx, PAGE);
        phdr += PROGRAM_HEADER;
        if (writable) {
            program(phdr, 1, 6, data_offset[DATA], code->data[DATA].size,
                    end_rw - data_offset[DATA], PAGE);
            phdr += PROGRAM_HEADER;
        }
        program(phdr, 0x6474e551, 6, 0, 0, 0, 16); /* PT_GNU_STACK */
    }
    memcpy(image + text, code->bytes, code->size);
    for (i = 0; i < STORAGE_COUNT; ++i)
        if (i != BSS && code->data[i].size)
            memcpy(image + data_offset[i], code->data[i].bytes, code->data[i].size);
    for (i = 0; i < sections; ++i)
        memcpy(image + shstrtab + name_offsets[i], names[i], strlen(names[i]) + 1);
    table = image + shoff;
    section(table + TEXT * SECTION_HEADER, name_offsets[TEXT], 1, 6, text_addr, text, code->size,
            target->text_align);
    section(table + SYMTAB * SECTION_HEADER, name_offsets[SYMTAB], 2, 0, 0, symtab, sym_size, 8);
    put_le(table + SYMTAB * SECTION_HEADER + 40, STRTAB, 4);
    put_le(table + SYMTAB * SECTION_HEADER + 44, plan.first_global, 4);
    put_le(table + SYMTAB * SECTION_HEADER + 56, SYMBOL, 8);
    section(table + STRTAB * SECTION_HEADER, name_offsets[STRTAB], 3, 0, 0, strtab, str_size, 1);
    section(table + SHSTRTAB * SECTION_HEADER, name_offsets[SHSTRTAB], 3, 0, 0,
            shstrtab, section_names_size, 1);
    for (i = 0; i < STORAGE_COUNT; ++i) {
        unsigned nr = storage_section((Storage)i);
        uint64_t address = executable && code->data[i].size ? base + data_offset[i] : 0;
        section(table + nr * SECTION_HEADER, name_offsets[nr], i == BSS ? 8 : 1,
                i == RODATA ? 2 : 3, address, data_offset[i], code->data[i].size,
                code->data[i].alignment);
    }
    if (!executable) {
        size_t next_anchor = 2, r = rela;
        if (anchors) {
            memcpy(image + strtab + next_name, anchor_name, sizeof anchor_name);
            next_name += sizeof anchor_name;
        }
        section(table + RELATEXT * SECTION_HEADER, name_offsets[RELATEXT], 4, 0, 0, rela, rela_size, 8);
        put_le(table + RELATEXT * SECTION_HEADER + 40, SYMTAB, 4);
        put_le(table + RELATEXT * SECTION_HEADER + 44, TEXT, 4);
        put_le(table + RELATEXT * SECTION_HEADER + 56, RELA, 8);
        section(table + PROFILE * SECTION_HEADER, name_offsets[PROFILE], 1, 0, 0,
                profile, profile_size, 1);
        memcpy(image + profile, target->name, target_name_size);
        put_le(image + profile + target_name_size, target_layout(target), 4);
        section(table + TYPES * SECTION_HEADER, name_offsets[TYPES], 1, 0, 0, types, type_size, 1);
        for (i = 0; i < code->fix_count; ++i) {
            const Fixup *fix = &code->fixups[i];
            size_t id = fix->kind == FIX_OBJECT ? plan.objects[fix->target] : plan.functions[fix->target];
            if (fix->kind == FIX_CALL) {
                const Rule *call = target_rule(target, "call");
                relocation(image + r, fix->offset + target->call_field, id, target->call_reloc,
                           relocation_addend(target, call, target->call_field));
                r += RELA;
            } else if (target->rip_address) {
                const Rule *addr = target_rule(target, "addr.high");
                relocation(image + r, fix->offset + target->address_field, id, target->addr_hi_reloc,
                           relocation_addend(target, addr, target->address_field));
                r += RELA;
            } else {
                size_t low_id = id;
                if (!target->page_address) {
                    low_id = next_anchor++;
                    symbol(image + symtab + low_id * SYMBOL, 1, 0, TEXT, fix->offset, 0);
                }
                relocation(image + r, fix->offset, id, target->addr_hi_reloc, 0);
                relocation(image + r + RELA, fix->offset + 4, low_id, target->addr_lo_reloc, 0);
                r += 2 * RELA;
            }
        }
    }
    if (!executable && code->data_fix_count) {
        for (i = DATA; i <= RODATA; ++i) {
            unsigned nr = i == DATA ? RELADATA : RELARODATA;
            unsigned char *sh = table + nr * SECTION_HEADER;
            section(sh, name_offsets[nr], 4, 0, 0, data_rela[i], data_rela_size[i], 8);
            put_le(sh + 40, SYMTAB, 4);
            put_le(sh + 44, storage_section((Storage)i), 4);
            put_le(sh + 56, RELA, 8);
        }
        for (i = 0; i < code->data_fix_count; ++i) {
            const DataFixup *fix = &code->data_fixups[i];
            size_t id = fix->function ? plan.functions[fix->target] : plan.objects[fix->target];
            relocation(image + data_rela[fix->storage], fix->offset, id, target->absolute_reloc, 0);
            data_rela[fix->storage] += RELA;
        }
    }
    symbol(image + symtab + SYMBOL, 0, 3, TEXT, text_addr, 0);
    if (executable) {
        memcpy(image + strtab + next_name, start_name, sizeof start_name);
        symbol(image + symtab + plan.first_global * SYMBOL, next_name, 0x12, TEXT, text_addr,
               code->entry_size);
        next_name += sizeof start_name;
    }
    for (i = 0; i < module->count; ++i) {
        const Function *f = &module->functions[i];
        size_t id = plan.functions[i];
        size_t length = strlen(f->name) + 1;
        if (!id)
            continue;
        memcpy(image + strtab + next_name, f->name, length);
        symbol(image + symtab + id * SYMBOL, next_name, f->internal ? 0x02 : 0x12,
               f->declared ? 0 : TEXT, f->declared ? 0 : text_addr + f->offset, f->size);
        if (!executable) {
            unsigned char sig[FN_TYPES];
            signature(sig, f);
            memcpy(image + types + (id - plan.first_named) * type_stride, sig, type_stride);
        }
        next_name += length;
    }
    for (i = 0; i < module->global_count; ++i) {
        const Global *g = &module->globals[i];
        size_t id = plan.objects[i];
        size_t length = strlen(g->name) + 1;
        unsigned nr = storage_section(g->storage);
        size_t value = executable ? base + data_offset[g->storage] + g->offset : g->offset;
        if (!id)
            continue;
        memcpy(image + strtab + next_name, g->name, length);
        symbol(image + symtab + id * SYMBOL, next_name, g->internal ? 0x01 : 0x11,
               g->declared ? 0 : nr, g->declared ? 0 : value, g->declared ? 0 : g->size);
        if (!executable) {
            unsigned char sig[FN_TYPES];
            global_signature(sig, g);
            memcpy(image + types + (id - plan.first_named) * type_stride, sig, type_stride);
        }
        next_name += length;
    }
    *image_length = image_size;
    return image;
}

void elf_write(const char *path, const Target *target, const Module *module, Code *code, int executable)
{
    size_t size;
    unsigned char *image = elf_image(target, module, code, executable, &size);
    host_write(path, image, size, executable);
    host_resize(image, 0);
}

typedef struct {
    const unsigned char *bytes;
    size_t size;
} Span;

static uint64_t get_le(const unsigned char *p, unsigned width)
{
    uint64_t value = 0;
    unsigned i;
    for (i = 0; i < width; ++i)
        value |= (uint64_t)p[i] << (8 * i);
    return value;
}

static Span range(Span file, uint64_t offset, uint64_t size, Location loc)
{
    if (offset > file.size || size > file.size - offset)
        fail(loc, "ELF range falls outside file", NULL);
    return (Span){file.bytes + (size_t)offset, (size_t)size};
}

static const unsigned char *section_header(Span table, unsigned index)
{
    return table.bytes + index * SECTION_HEADER;
}

static Span section_contents(Span file, Span table, unsigned index,
                            unsigned type, Location loc)
{
    const unsigned char *sh = section_header(table, index);
    if (get_le(sh + 4, 4) != type)
        fail(loc, "unexpected ccx ELF section type", NULL);
    return range(file, get_le(sh + 24, 8), get_le(sh + 32, 8), loc);
}

static const char *symbol_name(Span strings, uint64_t offset, Location loc)
{
    Span text = range(strings, offset, 0, loc);
    const unsigned char *end = memchr(text.bytes, 0, strings.size - (size_t)offset);
    if (!end || end == text.bytes || end - text.bytes >= NAME_SIZE)
        fail(loc, "invalid ELF symbol name", NULL);
    return (const char *)text.bytes;
}

static int external_function(const Module *module, const char *name)
{
    unsigned i;
    for (i = 0; i < module->count; ++i)
        if (!module->functions[i].internal && !strcmp(module->functions[i].name, name))
            return (int)i;
    return -1;
}

static int external_global(const Module *module, const char *name)
{
    unsigned i;
    for (i = 0; i < module->global_count; ++i)
        if (!module->globals[i].internal && !strcmp(module->globals[i].name, name))
            return (int)i;
    return -1;
}

static unsigned register_symbol(Module *module, const char *name, Location loc,
                                int declared, int internal, size_t offset, size_t size,
                                const unsigned char type[FN_TYPES])
{
    int id = internal ? -1 : external_function(module, name);
    Function *f;
    unsigned i, argc = type[0];
    uint64_t shape = get_le(type + TYPE_BYTES, 8);
    Byval returns = {(unsigned)get_le(type + LEGACY_FN_TYPES, 2), type[LEGACY_FN_TYPES + 2]};
    if (argc > MAX_ARGS || type[1] > VOID || shape > INT64_MAX || type[LEGACY_FN_TYPES + 3])
        fail(loc, "malformed linked function signature", name);
    if ((returns.size || returns.alignment) && (type[1] != PTR || !valid_byval(returns)))
        fail(loc, "malformed linked aggregate return", name);
    for (i = 0; i < MAX_ARGS; ++i) {
        const unsigned char *param = type + 2 + i * ARG_TYPE_BYTES;
        Byval byval = {(unsigned)get_le(param + 2, 2), param[1]};
        if (i < argc ? param[0] >= VOID ||
                        ((byval.size || byval.alignment) && (param[0] != PTR || !valid_byval(byval)))
                     : get_le(param, ARG_TYPE_BYTES) != 0)
            fail(loc, "malformed linked parameter type", name);
    }
    if (!strcmp(name, "_start"))
        fail(loc, "symbol reserved by executable startup", name);
    if (!internal && external_global(module, name) >= 0)
        fail(loc, "symbol is both a function and a global object", name);
    if (id >= 0) {
        unsigned char previous[FN_TYPES];
        f = &module->functions[id];
        signature(previous, f);
        if (memcmp(previous, type, TYPE_BYTES) || f->return_layout.size != returns.size ||
            f->return_layout.alignment != returns.alignment ||
            (f->abi_shape && shape && f->abi_shape != shape))
            fail(loc, "incompatible linked function signatures", name);
        if (shape)
            f->abi_shape = shape;
        if (declared)
            return (unsigned)id;
        if (!f->declared)
            fail(loc, "duplicate linked symbol", name);
    } else {
        if (module->count == MAX_FUNCS)
            fail(loc, "too many linked symbols", NULL);
        id = (int)module->count++;
        f = &module->functions[id];
        strcpy(f->name, name);
    }
    f->argc = argc;
    f->result = (Type)type[1];
    f->return_layout = returns;
    if (shape)
        f->abi_shape = shape;
    ir_reserve_definitions(f, argc, loc);
    for (i = 0; i < argc; ++i) {
        const unsigned char *param = type + 2 + i * ARG_TYPE_BYTES;
        f->def[i].type = (Type)param[0];
        f->def[i].byval = (Byval){(unsigned)get_le(param + 2, 2), param[1]};
    }
    f->loc = loc;
    f->declared = declared;
    f->internal = internal;
    f->offset = offset;
    f->size = size;
    return (unsigned)id;
}

static unsigned register_global(Module *module, const char *name, Location loc, int declared,
                                int internal, Storage storage, size_t offset, unsigned size,
                                unsigned alignment)
{
    int previous = internal ? -1 : external_global(module, name);
    Global *g;
    if (!strcmp(name, "_start"))
        fail(loc, "symbol reserved by executable startup", name);
    if (!internal && external_function(module, name) >= 0)
        fail(loc, "symbol is both a function and a global object", name);
    if (previous >= 0) {
        g = &module->globals[previous];
        if (g->size != size || g->alignment != alignment ||
            (g->storage == RODATA) != (storage == RODATA))
            fail(loc, "incompatible linked global objects", name);
        if (declared)
            return (unsigned)previous;
        if (!g->declared)
            fail(loc, "duplicate linked symbol", name);
    } else {
        if (module->global_count == MAX_GLOBALS)
            fail(loc, "too many linked global objects", NULL);
        previous = (int)module->global_count++;
        g = &module->globals[previous];
        strcpy(g->name, name);
    }
    g->loc = loc;
    g->declared = declared;
    g->internal = internal;
    g->size = size;
    g->alignment = alignment;
    g->storage = storage;
    g->offset = offset;
    return (unsigned)previous;
}

typedef struct {
    size_t size, offset;
    unsigned alignment;
} LinkedData;

typedef struct {
    FixKind kind;
    unsigned id;
} LinkedSymbol;

static void link_sections(Span table, Span file, Code *code,
                          LinkedData data[STORAGE_COUNT], Location loc)
{
    unsigned i;
    for (i = 0; i < STORAGE_COUNT; ++i) {
        const unsigned char *sh = section_header(table, storage_section((Storage)i));
        uint64_t size = get_le(sh + 32, 8), align = get_le(sh + 48, 8);
        Span initialized = {0};
        if (get_le(sh + 4, 4) != (i == BSS ? 8u : 1u) ||
            get_le(sh + 8, 8) != (i == RODATA ? 2u : 3u) ||
            align > PAGE || (size && !align) || (align && (align & (align - 1))) ||
            size > (uint64_t)(i == BSS ? MAX_GLOBAL_SIZE : MAX_INITIALIZED_DATA))
            fail(loc, "invalid ELF global section", ir_storage_name((Storage)i));
        if (i != BSS)
            initialized = range(file, get_le(sh + 24, 8), size, loc);
        data[i].alignment = (unsigned)align;
        data[i].size = (size_t)size;
        data[i].offset = size ? code_data(code, (Storage)i, loc, initialized.bytes,
                                          (size_t)size, (unsigned)align) : 0;
    }
}

static unsigned link_global(Module *module, Location loc, const char *name, int internal,
                            unsigned section,
                            uint64_t offset, uint64_t size, const unsigned char *signature,
                            const LinkedData data[STORAGE_COUNT])
{
    uint64_t declared_size = get_le(signature, 4), align = get_le(signature + 4, 4);
    int readonly = signature[8];
    Storage storage = readonly ? RODATA : BSS;
    unsigned i;
    if (!declared_size || declared_size > MAX_GLOBAL_SIZE || !align ||
        align > PAGE || (align & (align - 1)) || readonly > 1)
        fail(loc, "invalid ELF global object layout", name);
    if (section) {
        for (i = 0; i < STORAGE_COUNT && storage_section((Storage)i) != section; ++i)
            continue;
        if (i == STORAGE_COUNT || readonly != (i == RODATA) ||
            data[i].alignment < align || offset % align || offset > data[i].size ||
            size != declared_size || size > data[i].size - offset)
            fail(loc, "invalid ELF global object placement", name);
        storage = (Storage)i;
        offset += data[i].offset;
    } else if (offset || size) {
        fail(loc, "invalid undefined ELF global object", name);
    }
    return register_global(module, name, loc, section == 0, internal, storage, (size_t)offset,
                           (unsigned)declared_size, (unsigned)align);
}

static void link_relocations(const Target *target, Code *code, Location loc, Span text,
                             Span relocs, Span symbols, const LinkedSymbol *ids,
                             size_t first, size_t start)
{
    size_t i, previous = 0;
    int have_previous = 0;
    const Rule *call = target_rule(target, "call");
    int64_t operands[MAX_OPERANDS] = {0};
    unsigned char call_bytes[8], address_bytes[8];
    unsigned call_size = target_bytes(target, call), address_size = 0;
    target_encode(target, call, operands, loc, call_bytes);
    if (target->rip_address) {
        const Rule *address = target_rule(target, "addr.high");
        operands[0] = target->scratch[0];
        address_size = target_bytes(target, address);
        target_encode(target, address, operands, loc, address_bytes);
    }
    for (i = 0; i < relocs.size; i += RELA) {
        const unsigned char *r = relocs.bytes + i;
        uint64_t offset = get_le(r, 8), info = get_le(r + 8, 8), index = info >> 32;
        unsigned type = (unsigned)(uint32_t)info;
        size_t origin = (size_t)offset, last = origin;
        uint64_t addend = get_le(r + 16, 8);
        LinkedSymbol s;
        Fixup *fix;
        if (index < first || index >= symbols.size / SYMBOL || offset >= text.size)
            fail(loc, "malformed ELF relocation", NULL);
        s = ids[index - first];
        if (type == target->call_reloc) {
            if (s.kind != FIX_FUNCTION_ADDRESS || origin < target->call_field ||
                addend != (uint64_t)relocation_addend(target, call, target->call_field))
                fail(loc, "unsupported or malformed call relocation", NULL);
            origin -= target->call_field;
            if (text.size - origin < call_size || memcmp(text.bytes + origin, call_bytes, call_size))
                fail(loc, "unsupported or malformed call relocation", NULL);
            last = origin + call_size - 1;
            s.kind = FIX_CALL;
        } else if (type == target->addr_hi_reloc && target->rip_address) {
            const Rule *address = target_rule(target, "addr.high");
            if (origin < target->address_field ||
                addend != (uint64_t)relocation_addend(target, address, target->address_field))
                fail(loc, "malformed relative address relocation", NULL);
            origin -= target->address_field;
            if (text.size - origin < address_size ||
                memcmp(text.bytes + origin, address_bytes, address_size))
                fail(loc, "malformed relative address relocation", NULL);
            last = origin + address_size - 1;
        } else if (type == target->addr_hi_reloc) {
            const unsigned char *lo, *anchor;
            uint64_t lo_info, lo_index;
            if (text.size - offset < 8 || relocs.size - i < 2 * RELA || addend)
                fail(loc, "incomplete or malformed ELF address relocation pair", NULL);
            lo = r + RELA;
            lo_info = get_le(lo + 8, 8);
            lo_index = lo_info >> 32;
            if (get_le(lo, 8) != offset + 4 || get_le(lo + 16, 8) ||
                (uint32_t)lo_info != target->addr_lo_reloc)
                fail(loc, "malformed ELF address relocation pair", NULL);
            if (target->page_address) {
                if (lo_index != index)
                    fail(loc, "page address relocations must name the same symbol", NULL);
            } else {
                if (lo_index < 2 || lo_index >= first)
                    fail(loc, "malformed ELF address relocation pair", NULL);
                anchor = symbols.bytes + lo_index * SYMBOL;
                if (anchor[4] || get_le(anchor + 6, 2) != TEXT || get_le(anchor + 8, 8) != offset ||
                    get_le(anchor + 16, 8))
                    fail(loc, "address relocation does not reference its local high anchor", NULL);
            }
            code_check_address(target, loc, text.bytes + offset);
            last += 7;
            i += RELA;
        } else {
            fail(loc, "unsupported ELF relocation type", NULL);
        }
        if ((have_previous && origin <= previous) || origin % target->text_align)
            fail(loc, "malformed ELF relocation", NULL);
        if (code->fix_count == MAX_FIXUPS)
            fail(loc, "too many linked relocations", NULL);
        previous = last;
        have_previous = 1;
        fix = &code->fixups[code->fix_count++];
        fix->loc = loc;
        fix->offset = start + origin;
        fix->target = s.id;
        fix->kind = s.kind;
    }
}

static void link_data_relocations(const Target *target, Code *code, Location loc, Span file,
                                  Span table, Storage storage, const LinkedData *data,
                                  const LinkedSymbol *ids, size_t first, size_t symbols)
{
    unsigned nr = storage == DATA ? RELADATA : RELARODATA;
    Span relocs = section_contents(file, table, nr, 4, loc);
    const unsigned char *section_meta = section_header(table, nr);
    size_t i;
    if (get_le(section_meta + 40, 4) != SYMTAB ||
        get_le(section_meta + 44, 4) != storage_section(storage) ||
        get_le(section_meta + 56, 8) != RELA || relocs.size % RELA)
        fail(loc, "invalid ELF data relocation table", NULL);
    for (i = 0; i < relocs.size; i += RELA) {
        const unsigned char *r = relocs.bytes + i;
        uint64_t offset = get_le(r, 8), info = get_le(r + 8, 8), index = info >> 32;
        const LinkedSymbol *symbol;
        if (!target->absolute_reloc || (uint32_t)info != target->absolute_reloc ||
            get_le(r + 16, 8) || index < first || index >= symbols ||
            offset > data->size || data->size - offset < 8)
            fail(loc, "malformed ELF data relocation", NULL);
        symbol = &ids[index - first];
        code_add_data_fixup(code, target, (DataFixup){loc, data->offset + (size_t)offset,
                            storage, symbol->id, symbol->kind == FIX_FUNCTION_ADDRESS});
    }
}

static void link_object(const Target *target, Module *module, Code *code,
                        Span file, Location loc)
{
    const unsigned char *header = range(file, 0, ELF_HEADER, loc).bytes;
    const unsigned char *section_meta;
    unsigned sections = (unsigned)get_le(header + 60, 2);
    Span table, text, syms, strings, relocs, profile, types;
    LinkedSymbol ids[MAX_FUNCS + MAX_GLOBALS];
    LinkedData data[STORAGE_COUNT];
    size_t first_named = 2, first_global, symbols, start = code->size, i, type_stride;
    size_t target_name_size = strlen(target->name) + 1;

    if (memcmp(header, "\177ELF\2\1\1", 7) || get_le(header + 16, 2) != 1 ||
        get_le(header + 18, 2) != target->machine || get_le(header + 20, 4) != 1 ||
        get_le(header + 48, 4) != target->flags || get_le(header + 52, 2) != ELF_HEADER ||
        get_le(header + 58, 2) != SECTION_HEADER || (sections != TYPES + 1 && sections != RELARODATA + 1))
        fail(loc, "expected a ccx ELF64 object for target", target->name);
    table = range(file, get_le(header + 40, 8), sections * SECTION_HEADER, loc);
    text = section_contents(file, table, TEXT, 1, loc);
    syms = section_contents(file, table, SYMTAB, 2, loc);
    strings = section_contents(file, table, STRTAB, 3, loc);
    relocs = section_contents(file, table, RELATEXT, 4, loc);
    profile = section_contents(file, table, PROFILE, 1, loc);
    types = section_contents(file, table, TYPES, 1, loc);
    if (profile.size != target_name_size + 4 ||
        memcmp(profile.bytes, target->name, target_name_size) ||
        get_le(profile.bytes + target_name_size, 4) != target_layout(target))
        fail(loc, "object target profile does not match", target->name);
    section_meta = section_header(table, SYMTAB);
    first_global = (size_t)get_le(section_meta + 44, 4);
    symbols = syms.size / SYMBOL;
    if (get_le(section_meta + 40, 4) != STRTAB || get_le(section_meta + 56, 8) != SYMBOL ||
        syms.size % SYMBOL || first_global < 2 || first_global > symbols)
        fail(loc, "invalid ELF symbol table", NULL);
    while (first_named < first_global && !syms.bytes[first_named * SYMBOL + 4])
        first_named++;
    type_stride = types.size == (symbols - first_named) * LEGACY_FN_TYPES ? LEGACY_FN_TYPES : FN_TYPES;
    if (symbols - first_named > MAX_FUNCS + MAX_GLOBALS ||
        types.size != (symbols - first_named) * type_stride)
        fail(loc, "invalid ELF symbol table", NULL);
    section_meta = section_header(table, RELATEXT);
    if (get_le(section_meta + 40, 4) != SYMTAB || get_le(section_meta + 44, 4) != TEXT ||
        get_le(section_meta + 56, 8) != RELA || relocs.size % RELA)
        fail(loc, "invalid ELF relocation table", NULL);
    if (text.size % target->text_align || text.size > MAX_CODE - start)
        fail(loc, "object code exceeds size limit or is misaligned", NULL);
    memcpy(code->bytes + start, text.bytes, text.size);
    code->size += text.size;
    link_sections(table, file, code, data, loc);
    for (i = first_named; i < symbols; ++i) {
        const unsigned char *s = syms.bytes + i * SYMBOL;
        unsigned char sig[FN_TYPES] = {0};
        unsigned section = (unsigned)get_le(s + 6, 2);
        unsigned binding = s[4] >> 4, kind = s[4] & 15;
        int internal = i < first_global;
        uint64_t offset = get_le(s + 8, 8), size = get_le(s + 16, 8);
        const char *name = symbol_name(strings, get_le(s, 4), loc);
        LinkedSymbol *mapped = &ids[i - first_named];
        memcpy(sig, types.bytes + (i - first_named) * type_stride, type_stride);
        if (binding != (internal ? 0u : 1u) || (internal && !section))
            fail(loc, "invalid ELF symbol binding", name);
        if (kind == 1) {
            mapped->kind = FIX_OBJECT;
            mapped->id = link_global(module, loc, name, internal, section, offset, size, sig, data);
        } else {
            if (kind != 2 || (section && section != TEXT) ||
                (section && (!size || (offset | size) % target->text_align || offset >= text.size ||
                             size > text.size - offset)) || (!section && (offset || size)))
                fail(loc, "unsupported or malformed ELF function symbol", name);
            mapped->kind = FIX_FUNCTION_ADDRESS;
            mapped->id = register_symbol(module, name, loc, !section, internal, start + (size_t)offset,
                                         (size_t)size, sig);
        }
    }
    link_relocations(target, code, loc, text, relocs, syms, ids, first_named, start);
    if (sections == RELARODATA + 1) {
        link_data_relocations(target, code, loc, file, table, DATA, &data[DATA], ids, first_named, symbols);
        link_data_relocations(target, code, loc, file, table, RODATA, &data[RODATA], ids, first_named, symbols);
    }
}

static void finish_link(const Target *target, Module *symbols, Code *code)
{
    int main_id = external_function(symbols, "main");
    if (main_id < 0 || symbols->functions[main_id].declared)
        fail((Location){0}, "missing main definition", NULL);
    code_bind_main(code, target, &symbols->functions[main_id]);
    code_bind_runtime(code, target, symbols);
}

void elf_link(const Target *target, Module *symbols, Code *code,
              const char *const *paths, unsigned count)
{
    unsigned i;
    code_start(code, target);
    for (i = 0; i < count; ++i) {
        size_t size;
        unsigned char *data = host_read_binary(paths[i], &size);
        link_object(target, symbols, code, (Span){data, size}, (Location){paths[i], 0, 0});
        host_resize(data, 0);
    }
    finish_link(target, symbols, code);
}

void elf_link_images(const Target *target, Module *symbols, Code *code,
                     const ElfImage *images, unsigned count)
{
    unsigned i;
    code_start(code, target);
    for (i = 0; i < count; ++i) {
        const ElfImage *image = &images[i];
        link_object(target, symbols, code, (Span){image->bytes, image->size}, (Location){image->path, 0, 0});
    }
    finish_link(target, symbols, code);
}
