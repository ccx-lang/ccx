#include "ccx.h"

#include <string.h>

enum {
    ELF_HEADER = 64, PROGRAM_HEADER = 56, SECTION_HEADER = 64, SYMBOL = 24, RELA = 24,
    TYPE_BYTES = 2 + MAX_ARGS, FN_TYPES = TYPE_BYTES + 8,
    LOAD_ADDRESS = 0x10000, PAGE = 4096, OBJECT_TEXT = 64, EXE_TEXT = 256,
    TEXT = 1, SYMTAB, STRTAB, SHSTRTAB, RELATEXT, PROFILE, TYPES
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
    for (i = 0; i < f->argc; ++i)
        out[2 + i] = (unsigned char)f->def[i].type;
    put_le(out + TYPE_BYTES, f->abi_shape, 8);
}

void elf_write(const char *path, const Target *target, const Module *module,
               const Code *code, int executable)
{
    static const char section_names[] =
        "\0.text\0.symtab\0.strtab\0.shstrtab\0.rela.text\0.ccx.target\0.ccx.types";
    const char start_name[] = "_start";
    size_t i, next_name = 1, next_sym = 2, str_size = 1;
    size_t text = executable ? EXE_TEXT : OBJECT_TEXT;
    uint64_t text_addr = executable ? LOAD_ADDRESS + text : 0;
    size_t symtab = align8(text + code->size);
    size_t sym_size = (2 + (unsigned)executable) * SYMBOL;
    size_t strtab;
    size_t shstrtab, rela, profile, types, shoff, image_size;
    size_t rela_size = executable ? 0 : code->fix_count * RELA;
    size_t target_name_size = strlen(target->name) + 1;
    size_t profile_size = executable ? 0 : target_name_size + 4;
    size_t type_size = executable ? 0 : module->count * FN_TYPES;
    unsigned sections = executable ? RELATEXT : TYPES + 1;
    unsigned char *image, *table;

    for (i = 0; i < module->count; ++i) {
        const Function *f = &module->functions[i];
        if (!executable || !f->declared) {
            str_size += strlen(f->name) + 1;
            sym_size += SYMBOL;
        }
    }
    if (executable)
        str_size += sizeof start_name;
    strtab = symtab + sym_size;
    shstrtab = strtab + str_size;
    rela = align8(shstrtab + sizeof section_names);
    profile = rela + rela_size;
    types = align8(profile + profile_size);
    shoff = align8(types + type_size);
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
        put_le(image + 56, 1, 2);
        put_le(phdr, 1, 4);                  /* PT_LOAD */
        put_le(phdr + 4, 5, 4);              /* PF_R | PF_X */
        put_le(phdr + 16, LOAD_ADDRESS, 8);
        put_le(phdr + 24, LOAD_ADDRESS, 8);
        put_le(phdr + 32, text + code->size, 8);
        put_le(phdr + 40, text + code->size, 8);
        put_le(phdr + 48, PAGE, 8);
    }
    memcpy(image + text, code->bytes, code->size);
    memcpy(image + shstrtab, section_names, sizeof section_names);
    table = image + shoff;
    section(table + TEXT * SECTION_HEADER, 1, 1, 6, text_addr, text, code->size, 4);
    section(table + SYMTAB * SECTION_HEADER, 7, 2, 0, 0, symtab, sym_size, 8);
    put_le(table + SYMTAB * SECTION_HEADER + 40, STRTAB, 4);
    put_le(table + SYMTAB * SECTION_HEADER + 44, 2, 4); /* first global symbol */
    put_le(table + SYMTAB * SECTION_HEADER + 56, SYMBOL, 8);
    section(table + STRTAB * SECTION_HEADER, 15, 3, 0, 0, strtab, str_size, 1);
    section(table + SHSTRTAB * SECTION_HEADER, 23, 3, 0, 0, shstrtab, sizeof section_names, 1);
    if (!executable) {
        section(table + RELATEXT * SECTION_HEADER, 33, 4, 0, 0, rela, rela_size, 8);
        put_le(table + RELATEXT * SECTION_HEADER + 40, SYMTAB, 4);
        put_le(table + RELATEXT * SECTION_HEADER + 44, TEXT, 4);
        put_le(table + RELATEXT * SECTION_HEADER + 56, RELA, 8);
        section(table + PROFILE * SECTION_HEADER, 44, 1, 0, 0, profile, profile_size, 1);
        memcpy(image + profile, target->name, target_name_size);
        put_le(image + profile + target_name_size, target_layout(target), 4);
        section(table + TYPES * SECTION_HEADER, 56, 1, 0, 0, types, type_size, 1);
        for (i = 0; i < module->count; ++i)
            signature(image + types + i * FN_TYPES, &module->functions[i]);
        for (i = 0; i < code->fix_count; ++i) {
            unsigned char *r = image + rela + i * RELA;
            const Fixup *fix = &code->fixups[i];
            put_le(r, fix->offset, 8);
            put_le(r + 8, ((uint64_t)(fix->target + 2) << 32) | target->call_reloc, 8);
        }
    }

    symbol(image + symtab + SYMBOL, 0, 3, 1, text_addr, 0);
    if (executable) {
        memcpy(image + strtab + next_name, start_name, sizeof start_name);
        symbol(image + symtab + next_sym++ * SYMBOL, next_name, 0x12, 1, text_addr,
               code->entry_size);
        next_name += sizeof start_name;
    }
    for (i = 0; i < module->count; ++i) {
        const Function *f = &module->functions[i];
        size_t length = strlen(f->name) + 1;
        if (executable && f->declared)
            continue;
        memcpy(image + strtab + next_name, f->name, length);
        symbol(image + symtab + next_sym++ * SYMBOL, next_name, 0x12, f->declared ? 0 : TEXT,
               f->declared ? 0 : text_addr + f->offset, f->size);
        next_name += length;
    }
    host_write(path, image, image_size, executable);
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

static unsigned register_symbol(Module *module, const char *name, Location loc,
                                int declared, size_t offset, size_t size,
                                const unsigned char type[FN_TYPES])
{
    int id = ir_function(module, name);
    Function *f;
    unsigned i, argc = type[0];
    uint64_t shape = get_le(type + TYPE_BYTES, 8);
    if (argc > MAX_ARGS || type[1] > VOID || shape > INT64_MAX)
        fail(loc, "malformed linked function signature", name);
    for (i = 0; i < MAX_ARGS; ++i)
        if (i < argc ? type[2 + i] >= VOID : type[2 + i] != 0)
            fail(loc, "malformed linked parameter type", name);
    if (!strcmp(name, "_start"))
        fail(loc, "symbol reserved by executable startup", name);
    if (id >= 0) {
        unsigned char previous[FN_TYPES];
        f = &module->functions[id];
        signature(previous, f);
        if (memcmp(previous, type, TYPE_BYTES) ||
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
    if (shape)
        f->abi_shape = shape;
    for (i = 0; i < argc; ++i)
        f->def[i].type = (Type)type[2 + i];
    f->loc = loc;
    f->declared = declared;
    f->offset = offset;
    f->size = size;
    return (unsigned)id;
}

static void link_object(const Target *target, Module *module, Code *code,
                        Span file, Location loc)
{
    const unsigned char *header = range(file, 0, ELF_HEADER, loc).bytes;
    const unsigned char *section_meta;
    Span table, text, syms, strings, relocs, profile, types;
    unsigned ids[MAX_FUNCS];
    size_t start = code->size, i, previous = 0, target_name_size = strlen(target->name) + 1;
    int64_t zero[MAX_OPERANDS] = {0};
    uint32_t placeholder = target_word(target, target_rule(target, "call"), zero, loc);

    if (memcmp(header, "\177ELF\2\1\1", 7) || get_le(header + 16, 2) != 1 ||
        get_le(header + 18, 2) != target->machine || get_le(header + 20, 4) != 1 ||
        get_le(header + 48, 4) != target->flags || get_le(header + 52, 2) != ELF_HEADER ||
        get_le(header + 58, 2) != SECTION_HEADER || get_le(header + 60, 2) != TYPES + 1)
        fail(loc, "expected a ccx ELF64 object for target", target->name);
    table = range(file, get_le(header + 40, 8), (TYPES + 1) * SECTION_HEADER, loc);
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
    if (get_le(section_meta + 40, 4) != STRTAB || get_le(section_meta + 44, 4) != 2 ||
        get_le(section_meta + 56, 8) != SYMBOL ||
        syms.size < 2 * SYMBOL || syms.size > (MAX_FUNCS + 2) * SYMBOL || syms.size % SYMBOL ||
        types.size != (syms.size / SYMBOL - 2) * FN_TYPES)
        fail(loc, "invalid ELF symbol table", NULL);
    section_meta = section_header(table, RELATEXT);
    if (get_le(section_meta + 40, 4) != SYMTAB || get_le(section_meta + 44, 4) != TEXT ||
        get_le(section_meta + 56, 8) != RELA || relocs.size % RELA)
        fail(loc, "invalid ELF relocation table", NULL);
    if (text.size % 4 || text.size > MAX_CODE - start)
        fail(loc, "object code exceeds size limit or is misaligned", NULL);
    memcpy(code->bytes + start, text.bytes, text.size);
    code->size += text.size;
    for (i = 2 * SYMBOL; i < syms.size; i += SYMBOL) {
        const unsigned char *s = syms.bytes + i;
        unsigned kind = (unsigned)get_le(s + 6, 2);
        uint64_t offset = get_le(s + 8, 8), size = get_le(s + 16, 8);
        const char *name = symbol_name(strings, get_le(s, 4), loc);
        if (s[4] != 0x12 || (kind && kind != TEXT) ||
            (kind && (!size || (offset | size) % 4 || offset >= text.size ||
                      size > text.size - offset)) ||
            (!kind && (offset || size)))
            fail(loc, "unsupported or malformed ELF function symbol", name);
        ids[i / SYMBOL - 2] =
            register_symbol(module, name, loc, !kind, start + (size_t)offset, (size_t)size,
                            types.bytes + (i / SYMBOL - 2) * FN_TYPES);
    }
    for (i = 0; i < relocs.size; i += RELA) {
        const unsigned char *r = relocs.bytes + i;
        uint64_t offset = get_le(r, 8), info = get_le(r + 8, 8), index = info >> 32;
        Fixup *fix;
        if ((uint32_t)info != target->call_reloc || get_le(r + 16, 8) ||
            index < 2 || index >= syms.size / SYMBOL || (i && offset <= previous) ||
            offset % 4 || offset >= text.size || get_le(text.bytes + offset, 4) != placeholder)
            fail(loc, "unsupported or malformed call relocation", NULL);
        if (code->fix_count == MAX_FIXUPS)
            fail(loc, "too many linked relocations", NULL);
        previous = (size_t)offset;
        fix = &code->fixups[code->fix_count++];
        fix->loc = loc;
        fix->offset = start + previous;
        fix->target = ids[index - 2];
    }
}

void elf_link(const Target *target, Module *symbols, Code *code,
              const char *const *paths, unsigned count)
{
    unsigned i;
    int main_id;
    code_start(code, target);
    for (i = 0; i < count; ++i) {
        size_t size;
        unsigned char *data = host_read_binary(paths[i], &size);
        link_object(target, symbols, code, (Span){data, size}, (Location){paths[i], 0, 0});
        host_resize(data, 0);
    }
    main_id = ir_function(symbols, "main");
    if (main_id < 0 || symbols->functions[main_id].declared)
        fail((Location){0}, "missing main definition", NULL);
    if (symbols->functions[main_id].argc || symbols->functions[main_id].result != I32)
        fail(symbols->functions[main_id].loc, "executable entry requires main() -> i32", NULL);
    code_patch_call(code, target, (Location){0}, 0, symbols->functions[main_id].offset);
    for (i = 0; i < code->fix_count; ++i) {
        const Fixup *fix = &code->fixups[i];
        const Function *f = &symbols->functions[fix->target];
        if (f->declared)
            fail(fix->loc, "undefined linked symbol", f->name);
        code_patch_call(code, target, fix->loc, fix->offset, f->offset);
    }
}
