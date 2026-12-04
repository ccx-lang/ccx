#ifndef CCX_H
#define CCX_H

#include <stddef.h>
#include <stdint.h>

#define NAME_SIZE 80
#define MAX_INSNS 64
#define MAX_RULES 128
#define MAX_RULE_STEPS 8
#define MAX_TARGET_SYSCALLS 32
#define MAX_FIELDS 16
#define MAX_OPERANDS 4
#define MAX_REG_ARGS 16
#define MAX_ARGS 32
#define MAX_BYVAL 4096
#define MAX_FUNCS 512
#define MAX_GLOBALS 2048
#define MAX_GLOBAL_SIZE (32 * 1024 * 1024)
#define MAX_INITIALIZED_DATA (2 * 1024 * 1024)
#define MAX_BLOCKS 256
#define MAX_VALUES 4096
#define MAX_IR_OPS 4096
#define MAX_STACK_OBJECT (64 * 1024)
#define MAX_CODE (2 * 1024 * 1024)
#define MAX_FIXUPS (MAX_CODE / 4)
#define MAX_DATA_RELOCS 4096

typedef struct {
    const char *path;
    unsigned line;
    unsigned column;
} Location;

typedef struct {
    const char *path;
    unsigned line;
} SourceLine;

typedef struct {
    char *text;
    SourceLine *lines;
    unsigned line_count;
    char *paths[128];
    unsigned path_count;
} CSource;

typedef struct {
    Location loc;
    char text[NAME_SIZE];
    const char *cursor;
    const char *token_start;
    size_t token_size;
    const char *path;
    const SourceLine *source_lines;
    unsigned source_line_count;
    unsigned line;
    unsigned column;
    int c_mode;
} Parser;

typedef struct {
    unsigned width;
    unsigned sign;
    unsigned align;
} Constraint;

typedef struct {
    unsigned dst, width, operand, src;
} Field;

typedef struct {
    char name[NAME_SIZE];
    uint64_t word;
    unsigned bytes, argc, fields;
    Constraint constraints[MAX_OPERANDS];
    Field field[MAX_FIELDS];
} Instruction;

typedef struct {
    unsigned instruction, dynamic;
    int64_t bindings[MAX_OPERANDS];
} RuleStep;

typedef struct {
    char name[NAME_SIZE];
    unsigned count;
    RuleStep steps[MAX_RULE_STEPS];
} Rule;

typedef struct {
    char name[NAME_SIZE];
    char os[NAME_SIZE], arch[NAME_SIZE], abi[NAME_SIZE];
    unsigned machine, flags, call_reloc, short_call_reloc, text_align;
    unsigned addr_hi_reloc, addr_lo_reloc, addr_low_bits, absolute_reloc;
    unsigned call_field, address_field;
    int page_address, rip_address, pc_end;
    unsigned stack, alignment, stack_return, result, second_result, indirect_result, link, scratch[3];
    unsigned aggregate_words;
    int aggregate_full, aggregate_stack, return_pointer, normalize_i32, save_scratch, syscall_stack;
    int branch_flags, unaligned_memory;
    unsigned int_align, long_align, ptr_align;
    unsigned char_signed;
    unsigned args[MAX_REG_ARGS], argc;
    unsigned instruction_count, rule_count, syscall_count;
    char syscall_names[MAX_TARGET_SYSCALLS][NAME_SIZE];
    unsigned syscall_numbers[MAX_TARGET_SYSCALLS];
    Instruction instructions[MAX_INSNS];
    Rule rules[MAX_RULES];
} Target;

typedef enum { I32, I64, PTR, VOID } Type;
typedef enum {
    BINARY, CALL, ICALL, RET, BR, CBR, ALLOC, PTRADD, LOAD, STORE, COMPARE, CAST, ADDRESS,
    UNREACHABLE, PTRDIFF
} Kind;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    int64_t integer;
} Value;

typedef struct {
    char label[NAME_SIZE];
    unsigned argc;
    Value args[MAX_ARGS];
} Edge;

typedef struct {
    unsigned size, alignment;
} Byval;

typedef struct {
    Location loc;
    Kind kind;
    char name[NAME_SIZE];
    Type type;
    unsigned result;
    unsigned argc;
    unsigned size, alignment;
    int volatile_access;
    Value callee, destination;
    Byval return_layout;
    Type arg_types[MAX_ARGS];
    Byval arg_byval[MAX_ARGS];
    Value args[MAX_ARGS];
    Edge edges[2];
} Operation;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    Type type;
    int block, order;
    Byval byval;
} Definition;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    unsigned param_base, argc, first, end;
} Block;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    Type result;
    Byval return_layout;
    int declared, internal, no_return;
    unsigned argc, definitions, blocks, operations;
    Definition *def;
    Block *block;
    Operation *op;
    unsigned def_capacity, block_capacity, op_capacity;
    size_t offset, size;
    uint64_t abi_shape;
} Function;

typedef enum { DATA, RODATA, BSS, STORAGE_COUNT } Storage;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    unsigned size, alignment;
    Storage storage;
    int declared, internal;
    size_t offset;
    unsigned char *initial;
} Global;

typedef struct {
    Location loc;
    char object[NAME_SIZE], symbol[NAME_SIZE];
    unsigned offset;
} DataRelocation;

typedef struct {
    char target[NAME_SIZE];
    unsigned layout;
    unsigned count;
    Function functions[MAX_FUNCS];
    unsigned global_count;
    Global globals[MAX_GLOBALS];
    DataRelocation *relocations;
    unsigned relocation_count, relocation_capacity;
} Module;

typedef enum { FIX_BLOCK, FIX_CALL, FIX_OBJECT, FIX_FUNCTION_ADDRESS, FIX_SHORT_CALL } FixKind;

typedef struct {
    Location loc;
    size_t offset;
    unsigned target;
    FixKind kind;
} Fixup;

typedef struct {
    size_t size, capacity;
    unsigned alignment;
    unsigned char *bytes;
} Data;

typedef struct {
    Location loc;
    size_t offset;
    Storage storage;
    unsigned target;
    int function;
} DataFixup;

typedef struct {
    size_t size, entry_size;
    unsigned fix_count, data_fix_count;
    unsigned char bytes[MAX_CODE];
    Fixup fixups[MAX_FIXUPS];
    DataFixup data_fixups[MAX_DATA_RELOCS];
    Data data[STORAGE_COUNT];
} Code;

_Noreturn void fail(Location loc, const char *message, const char *detail);
void *host_resize(void *old, size_t size);
char *host_read(const char *path);
unsigned char *host_read_cache(const char *path, size_t *size);
unsigned char *host_executable_bytes(const char *program, size_t *size);
void host_cache_directory(const char *path);
void host_publish_cache(const char *path, const void *bytes, size_t size);
uint64_t host_monotonic_ns(void);
char *host_read_optional(const char *path);
unsigned char *host_read_binary(const char *path, size_t *size);
void host_write(const char *path, const void *bytes, size_t size, int executable);

void parser_init(Parser *p, const char *path, const char *source);
void c_parser_init(Parser *p, const char *path, const CSource *source);
void next(Parser *p);
int take(Parser *p, const char *text);
void expect(Parser *p, const char *text);
void name(Parser *p, char out[NAME_SIZE]);
int64_t number(Parser *p);
uint64_t unsigned_number(Parser *p);
uint64_t c_number(Parser *p, int *is_unsigned, int *is_long);
unsigned c_literal_byte(const unsigned char **input, const unsigned char *end, Location loc);
int c_character_constant(Parser *p, int signed_char);
unsigned bounded(Parser *p, unsigned max);

void target_parse(Target *t, Parser *p);
unsigned target_layout(const Target *t);
const Rule *target_rule(const Target *t, const char *name);
int target_fits(const Target *t, const Rule *rule, const int64_t *args);
unsigned target_bytes(const Target *t, const Rule *rule);
void target_encode(const Target *t, const Rule *rule, const int64_t *args,
                   Location loc, unsigned char *out);
uint32_t target_word(const Target *t, const Rule *rule, const int64_t *args, Location loc);

void ir_parse(Module *m, Parser *p);
void ir_validate(const Module *m);
const char *ir_type_name(Type type);
int valid_byval(Byval layout);
void ir_reserve_definitions(Function *f, unsigned count, Location loc);
unsigned ir_define(Function *f, Location loc, const char *id, Type type, int block, int order);
Block *ir_append_block(Function *f, Location loc);
Operation *ir_append(Function *f, Location loc, Kind kind);
void ir_free_function(Function *f);
void ir_free_module(Module *m);
void ir_data_relocation(Module *m, Location loc, const char *object, unsigned offset, const char *symbol);
void ir_write(const char *path, const Module *m);
enum { DIGEST_SIZE = 32 };

typedef struct {
    uint32_t state[8];
    uint64_t size;
    unsigned used;
    unsigned char block[64];
} Digest;

typedef struct {
    const char *directory;
    unsigned char compiler[DIGEST_SIZE], target[DIGEST_SIZE];
} ModuleCache;

typedef struct {
    Location loc;
    unsigned first, count;
} CoverageSite;

typedef struct {
    CoverageSite *sites;
    unsigned count, capacity, counters;
    int entry_args;
    Digest sources;
} Coverage;

typedef struct SourceModule SourceModule;
typedef enum { MODULE_SOURCE, MODULE_TARGET_LAYOUT, MODULE_TARGET_LINUX } ModuleKind;

const char *target_module_constant(const Target *target, ModuleKind kind, unsigned index, int *value);

typedef struct {
    SourceModule *module;
    Location loc;
    char alias[NAME_SIZE];
} SourceImport;

typedef struct {
    const char *start, *end;
    const char *signature, *body;
    int order;
    char text[3 * NAME_SIZE + 32];
} HostEdit;

struct SourceModule {
    char name[NAME_SIZE];
    const char *path;
    char *text;
    Parser body;
    HostEdit *host_edits;
    unsigned host_edit_count, host_edit_capacity;
    SourceImport *imports;
    unsigned import_count;
    ModuleKind kind;
    int visit, defines_symbols;
    unsigned char interface_digest[DIGEST_SIZE], cache_key[DIGEST_SIZE];
    unsigned char *artifact, *interface_data;
    size_t interface_size, object_size;
};

void digest_init(Digest *d);
void digest_update(Digest *d, const void *data, size_t size);
void digest_finish(Digest *d, unsigned char output[DIGEST_SIZE]);

void c_parse(Module *m, const Target *t, Parser *p);
void c_parse_covered(Module *m, const Target *t, Parser *p, Coverage *coverage);
typedef struct {
    uint16_t functions[MAX_FUNCS], globals[MAX_GLOBALS];
} ModuleOwnership;

void c_parse_modules(Module *m, const Target *t, SourceModule *const *order, unsigned count,
                     const SourceModule *entry, ModuleOwnership *owners, const ModuleCache *cache,
                     int host_c, Coverage *coverage);
int ir_function(const Module *m, const char *name);
int ir_global(const Module *m, const char *name);
const char *ir_storage_name(Storage storage);
int ir_block(const Function *f, const char *name);
int ir_block_reachable(const Function *f, unsigned index);
int ir_value(const Function *f, const char *name);

void compile(Code *code, Module *module, const Target *target, int executable, int relocatable);
void code_start(Code *code, const Target *target);
void code_reset(Code *code);
void code_bind_main(Code *code, const Target *target, const Function *main);
void code_bind_runtime(Code *code, const Target *target, Module *m);
void code_patch_call(Code *code, const Target *target, Location loc, size_t from, size_t to);
void code_resolve(Code *code, const Target *target, const Module *module,
                  size_t base, size_t text, const size_t storage[STORAGE_COUNT]);
void code_add_data_fixup(Code *code, const Target *target, DataFixup fix);
void code_resolve_data(Code *code, const Module *module, uint64_t base,
                       size_t text, const size_t storage[STORAGE_COUNT]);
void code_check_address(const Target *target, Location loc, const unsigned char *bytes);
size_t code_data(Code *code, Storage storage, Location loc, const unsigned char *bytes,
                 size_t size, unsigned alignment);
void put_le(unsigned char *dst, uint64_t value, unsigned width);
typedef struct {
    const char *path;
    unsigned char *bytes;
    size_t size;
} ElfImage;

unsigned char *elf_image(const Target *target, const Module *module, Code *code,
                         int executable, size_t *image_length);
void elf_link_images(const Target *target, Module *symbols, Code *code,
                     const ElfImage *images, unsigned count, const char *entry);
typedef struct {
    const char *program, *cache_directory, *statistics, *coverage_map;
} BuildOptions;

typedef enum { BUILD_EXECUTABLE, BUILD_OBJECT, BUILD_HOST_C } BuildFormat;

void build_compiler(const char *manifest, const char *output, const char *target_path,
                    Target *t, Module *m, Code *code, BuildFormat format, const BuildOptions *options);
void coverage_begin(Coverage *coverage, const Target *target);
void coverage_executable(const char *output, const char *map, const Target *target,
                     Module *module, Code *code, Coverage *coverage, const char *source_path);
void elf_write(const char *path, const Target *target, const Module *module,
               Code *code, int executable);
void elf_link(const Target *target, Module *symbols, Code *code,
              const char *const *paths, unsigned count);

#endif
