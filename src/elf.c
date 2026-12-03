#include "ccx.h"

#include <string.h>

enum {
    ELF_HEADER = 64, PROGRAM_HEADER = 56, SECTION_HEADER = 64, SYMBOL = 24,
    LOAD_ADDRESS = 0x10000, PAGE = 4096, OBJECT_TEXT = 64, EXE_TEXT = 256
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

void elf_write(const char *path, const Target *target, const Module *module,
               const Code *code, int executable)
{
    static const char section_names[] = "\0.text\0.symtab\0.strtab\0.shstrtab";
    const char start_name[] = "_start";
    size_t i, next_name = 1, next_sym = 2, str_size = 1;
    size_t text = executable ? EXE_TEXT : OBJECT_TEXT;
    uint64_t text_addr = executable ? LOAD_ADDRESS + text : 0;
    size_t symtab = align8(text + code->size);
    size_t sym_size = (module->count + 2 + (unsigned)executable) * SYMBOL;
    size_t strtab = symtab + sym_size;
    size_t shstrtab, shoff, image_size;
    unsigned char *image, *table;

    for (i = 0; i < module->count; ++i)
        str_size += strlen(module->functions[i].name) + 1;
    if (executable)
        str_size += sizeof start_name;
    shstrtab = strtab + str_size;
    shoff = align8(shstrtab + sizeof section_names);
    image_size = shoff + 5 * SECTION_HEADER;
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
    put_le(image + 60, 5, 2);
    put_le(image + 62, 4, 2);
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
    section(table + SECTION_HEADER, 1, 1, 6, text_addr, text, code->size, 4);
    section(table + 2 * SECTION_HEADER, 7, 2, 0, 0, symtab, sym_size, 8);
    put_le(table + 2 * SECTION_HEADER + 40, 3, 4); /* link to string table */
    put_le(table + 2 * SECTION_HEADER + 44, 2, 4); /* first global symbol */
    put_le(table + 2 * SECTION_HEADER + 56, SYMBOL, 8);
    section(table + 3 * SECTION_HEADER, 15, 3, 0, 0, strtab, str_size, 1);
    section(table + 4 * SECTION_HEADER, 23, 3, 0, 0, shstrtab, sizeof section_names, 1);

    symbol(image + symtab + SYMBOL, 0, 3, 1, text_addr, 0);
    if (executable) {
        memcpy(image + strtab + next_name, start_name, sizeof start_name);
        symbol(image + symtab + next_sym++ * SYMBOL, next_name, 0x12, 1, text_addr,
               module->functions[0].offset);
        next_name += sizeof start_name;
    }
    for (i = 0; i < module->count; ++i) {
        const Function *f = &module->functions[i];
        size_t length = strlen(f->name) + 1;
        memcpy(image + strtab + next_name, f->name, length);
        symbol(image + symtab + next_sym++ * SYMBOL, next_name, 0x12, 1,
               text_addr + f->offset, f->size);
        next_name += length;
    }
    host_write(path, image, image_size, executable);
    host_resize(image, 0);
}
